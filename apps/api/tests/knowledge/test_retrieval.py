"""Unit tests for KnowledgeRetriever (in-memory SQLite + in-memory vector store)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401  (register all tables)
from app.db.base import Base
from app.db.postgres import create_session_factory
from app.knowledge.retrieval import KnowledgeRetriever
from app.knowledge.types import (
    EmbeddingError,
    KnowledgeError,
    VectorHit,
    VectorStoreError,
)
from app.models.knowledge import DocumentChunk, KnowledgeDocument
from tests.knowledge.eval_corpus import (
    DATA_DICTIONARY,
    ETL_RUNBOOK,
    EVAL_WORKSPACE_ID,
    SQL_GUIDELINES,
    VALIDATION_POLICY,
    add_document,
    index_corpus,
)
from tests.knowledge.fakes import HashingEmbeddings, InMemoryVectorStore

Scenario = Callable[
    [
        async_sessionmaker[AsyncSession],
        HashingEmbeddings,
        InMemoryVectorStore,
        dict[str, KnowledgeDocument],
    ],
    Awaitable[None],
]


def run_scenario(scenario: Scenario) -> None:
    async def main() -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        embeddings, store = HashingEmbeddings(), InMemoryVectorStore()
        async with factory() as session:
            docs = await index_corpus(session, embeddings, store)
        try:
            await scenario(factory, embeddings, store, docs)
        finally:
            await engine.dispose()

    asyncio.run(main())


def make_retriever(embeddings: Any, store: Any, **overrides: Any) -> KnowledgeRetriever:
    options: dict[str, Any] = {
        "default_top_k": 5,
        "max_top_k": 10,
        "min_similarity": -1.0,
        "max_context_chars": 12_000,
        "question_max_chars": 200,
    }
    options.update(overrides)
    return KnowledgeRetriever(embeddings, store, **options)


EMAIL_Q = "How must customer email addresses be validated?"


def test_retrieve_ranks_and_builds_canonical_sources() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        # Poison vector metadata: sources must come from PostgreSQL, not from here.
        for key, record in list(store.records.items()):
            store.records[key] = type(record)(
                vector_id=record.vector_id,
                workspace_id=record.workspace_id,
                document_id=record.document_id,
                chunk_id=record.chunk_id,
                embedding=record.embedding,
                metadata={"content": "FORGED", "page_number": 999, "document_name": "Fake"},
            )
        retriever = make_retriever(emb, store)
        async with factory() as session:
            result = await retriever.retrieve(
                session, f"  {EMAIL_Q}  ", workspace_id=EVAL_WORKSPACE_ID
            )
        assert result.query == EMAIL_Q
        assert [s.source_id for s in result.sources] == ["S1", "S2", "S3", "S4", "S5"]
        top = result.sources[0]
        assert top.document_name == VALIDATION_POLICY.name
        assert top.original_filename == VALIDATION_POLICY.filename
        assert top.page_number == 2
        assert top.content == VALIDATION_POLICY.chunks[1].content
        assert top.document_id == docs[VALIDATION_POLICY.name].id
        sims = [s.similarity for s in result.sources]
        assert sims == sorted(sims, reverse=True)
        assert all("FORGED" not in s.content for s in result.sources)
        assert len({s.chunk_id for s in result.sources}) == 5
        d = result.diagnostics
        assert (d.top_k, d.returned, d.candidates) == (5, 5, 15)
        assert d.discarded_stale == d.discarded_low_similarity == d.discarded_context_budget == 0
        assert d.embedding_ms >= 0
        assert d.search_ms >= 0
        assert d.validation_ms >= 0

    run_scenario(scenario)


def test_markdown_section_path_is_tuple() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store, default_top_k=1)
        async with factory() as session:
            result = await retriever.retrieve(
                session, "Which columns need an index?", workspace_id=EVAL_WORKSPACE_ID
            )
        assert result.sources[0].section_path == (
            "SQL Development Guidelines",
            "Performance",
            "Indexing",
        )
        assert result.sources[0].page_number is None

    run_scenario(scenario)


def test_document_filter_excludes_other_documents() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store)
        wanted = docs[ETL_RUNBOOK.name].id
        async with factory() as session:
            result = await retriever.retrieve(
                session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID, document_ids=[wanted]
            )
        assert result.sources
        assert {s.document_id for s in result.sources} == {wanted}

    run_scenario(scenario)


class IgnoresFilterStore(InMemoryVectorStore):
    """A misbehaving store that ignores the document filter."""

    def query(
        self,
        workspace_id: str,
        embedding: Sequence[float],
        top_k: int,
        document_ids: Sequence[str] | None = None,
    ) -> list[VectorHit]:
        return super().query(workspace_id, embedding, top_k, None)


def test_document_filter_enforced_again_in_postgres() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        leaky = IgnoresFilterStore()
        leaky.records = store.records
        retriever = make_retriever(emb, leaky)
        wanted = docs[SQL_GUIDELINES.name].id
        async with factory() as session:
            result = await retriever.retrieve(
                session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID, document_ids=[wanted]
            )
        assert {s.document_id for s in result.sources} == {wanted}
        assert result.diagnostics.discarded_stale > 0

    run_scenario(scenario)


def test_empty_document_ids_returns_empty_without_search() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        store.fail_on_query = True  # would raise if searched
        retriever = make_retriever(emb, store)
        async with factory() as session:
            result = await retriever.retrieve(
                session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID, document_ids=[]
            )
        assert result.sources == []
        assert result.diagnostics.candidates == 0
        assert emb.query_calls == 0

    run_scenario(scenario)


def test_stale_vector_for_deleted_chunk_is_discarded() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        doc = docs[VALIDATION_POLICY.name]
        async with factory() as session:
            await session.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.document_id == doc.id, DocumentChunk.chunk_index == 1
                )
            )
            await session.commit()
        retriever = make_retriever(emb, store, default_top_k=3)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert result.diagnostics.discarded_stale >= 1
        assert all(s.content != VALIDATION_POLICY.chunks[1].content for s in result.sources)

    run_scenario(scenario)


def test_document_not_indexed_is_discarded() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        doc = docs[VALIDATION_POLICY.name]
        async with factory() as session:
            await session.execute(
                update(KnowledgeDocument)
                .where(KnowledgeDocument.id == doc.id)
                .values(status="failed")
            )
            await session.commit()
        retriever = make_retriever(emb, store)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert doc.id not in {s.document_id for s in result.sources}
        assert result.diagnostics.discarded_stale == len(VALIDATION_POLICY.chunks)

    run_scenario(scenario)


def test_embedding_model_mismatch_is_discarded() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        doc = docs[DATA_DICTIONARY.name]
        async with factory() as session:
            await session.execute(
                update(DocumentChunk)
                .where(DocumentChunk.document_id == doc.id)
                .values(embedding_model="other/model")
            )
            await session.commit()
        retriever = make_retriever(emb, store)
        async with factory() as session:
            result = await retriever.retrieve(
                session,
                "What are the allowed transaction status values?",
                workspace_id=EVAL_WORKSPACE_ID,
            )
        assert doc.id not in {s.document_id for s in result.sources}
        assert result.diagnostics.discarded_stale >= 1

    run_scenario(scenario)


def test_vector_id_mismatch_is_discarded() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        doc = docs[VALIDATION_POLICY.name]
        async with factory() as session:
            await session.execute(
                update(DocumentChunk)
                .where(DocumentChunk.document_id == doc.id, DocumentChunk.chunk_index == 1)
                .values(vector_id=str(uuid4()))
            )
            await session.commit()
        retriever = make_retriever(emb, store, default_top_k=1)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert result.sources[0].page_number != 2
        assert result.diagnostics.discarded_stale == 1

    run_scenario(scenario)


def test_unknown_or_malformed_chunk_ids_are_stale() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        orphan = next(iter(store.records.values()))
        store.records["not-a-uuid"] = type(orphan)(
            vector_id="not-a-uuid",
            workspace_id=orphan.workspace_id,
            document_id=orphan.document_id,
            chunk_id="not-a-uuid",
            embedding=emb.embed_query(EMAIL_Q),
            metadata={},
        )
        retriever = make_retriever(emb, store)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert result.diagnostics.discarded_stale == 1
        assert result.diagnostics.returned == 5

    run_scenario(scenario)


def test_low_similarity_hits_are_discarded() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store, min_similarity=0.5)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert all(s.similarity >= 0.5 for s in result.sources)
        assert result.diagnostics.discarded_low_similarity >= 1
        strict = make_retriever(emb, store, min_similarity=0.99)
        async with factory() as session:
            none = await strict.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert none.sources == []
        assert none.diagnostics.discarded_low_similarity == none.diagnostics.candidates

    run_scenario(scenario)


def test_context_budget_limits_sources() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        budget = len(VALIDATION_POLICY.chunks[1].content) + 10
        retriever = make_retriever(emb, store, max_context_chars=budget)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        total = sum(len(s.content) for s in result.sources)
        assert total <= budget
        assert result.diagnostics.discarded_context_budget >= 1
        assert result.diagnostics.returned + result.diagnostics.discarded_context_budget == 5
        assert [s.source_id for s in result.sources] == [
            f"S{i}" for i in range(1, len(result.sources) + 1)
        ]

    run_scenario(scenario)


def test_first_source_truncated_when_alone_exceeds_budget() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store, max_context_chars=40)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert len(result.sources) == 1
        assert result.sources[0].content == VALIDATION_POLICY.chunks[1].content[:40]
        assert result.diagnostics.discarded_context_budget == 4

    run_scenario(scenario)


def test_top_k_is_clamped() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store, max_top_k=7)
        async with factory() as session:
            high = await retriever.retrieve(
                session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID, top_k=100
            )
            low = await retriever.retrieve(
                session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID, top_k=0
            )
        assert high.diagnostics.top_k == 7
        assert len(high.sources) == 7
        assert low.diagnostics.top_k == 1
        assert len(low.sources) == 1

    run_scenario(scenario)


def test_candidate_request_is_capped() -> None:
    seen: list[int] = []

    class Recording(InMemoryVectorStore):
        def query(
            self,
            workspace_id: str,
            embedding: Sequence[float],
            top_k: int,
            document_ids: Sequence[str] | None = None,
        ) -> list[VectorHit]:
            seen.append(top_k)
            return []

    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, Recording(), oversample=20)
        async with factory() as session:
            result = await retriever.retrieve(
                session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID, top_k=10
            )
        assert seen == [50]
        assert result.sources == []

    run_scenario(scenario)


@pytest.mark.parametrize(
    ("question", "code"),
    [("", "invalid_question"), ("   \n\t", "invalid_question"), ("x" * 201, "question_too_long")],
)
def test_invalid_questions_rejected(question: str, code: str) -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store)
        async with factory() as session:
            with pytest.raises(KnowledgeError) as info:
                await retriever.retrieve(session, question, workspace_id=EVAL_WORKSPACE_ID)
        assert info.value.code == code
        assert emb.query_calls == 0

    run_scenario(scenario)


def test_vector_store_error_propagates() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        store.fail_on_query = True
        retriever = make_retriever(emb, store)
        async with factory() as session:
            with pytest.raises(VectorStoreError) as info:
                await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert info.value.code == "vector_store_unavailable"

    run_scenario(scenario)


def test_unexpected_vector_store_exception_is_wrapped() -> None:
    class Broken(InMemoryVectorStore):
        def query(
            self,
            workspace_id: str,
            embedding: Sequence[float],
            top_k: int,
            document_ids: Sequence[str] | None = None,
        ) -> list[VectorHit]:
            raise RuntimeError("chroma exploded at /secret/path")

    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, Broken())
        async with factory() as session:
            with pytest.raises(VectorStoreError) as info:
                await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert info.value.code == "vector_store_error"
        assert "secret" not in info.value.message

    run_scenario(scenario)


def test_embedding_failure_is_wrapped() -> None:
    class BrokenEmbeddings(HashingEmbeddings):
        def embed_query(self, text: str) -> list[float]:
            raise OSError("model file missing")

    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(BrokenEmbeddings(), store)
        async with factory() as session:
            with pytest.raises(EmbeddingError) as info:
                await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert info.value.code == "embedding_failed"

    run_scenario(scenario)


def test_logs_never_contain_question_or_content(caplog: pytest.LogCaptureFixture) -> None:
    secret_q = "How must customer email addresses be validated zebracorn?"

    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        retriever = make_retriever(emb, store)
        with caplog.at_level(logging.DEBUG, logger="app.knowledge.retrieval"):
            async with factory() as session:
                result = await retriever.retrieve(session, secret_q, workspace_id=EVAL_WORKSPACE_ID)
        assert result.sources
        records = [r for r in caplog.records if r.name == "app.knowledge.retrieval"]
        assert records
        dumped = " ".join(f"{r.getMessage()} {r.__dict__}" for r in records)
        assert "zebracorn" not in dumped
        assert "RFC 5322" not in dumped

    run_scenario(scenario)


def test_added_document_with_other_status_is_ignored() -> None:
    async def scenario(factory, emb, store, docs) -> None:  # type: ignore[no-untyped-def]
        async with factory() as session:
            pending = await add_document(session, emb, store, VALIDATION_POLICY, status="indexing")
        retriever = make_retriever(emb, store, default_top_k=10)
        async with factory() as session:
            result = await retriever.retrieve(session, EMAIL_Q, workspace_id=EVAL_WORKSPACE_ID)
        assert pending.id not in {s.document_id for s in result.sources}

    run_scenario(scenario)
