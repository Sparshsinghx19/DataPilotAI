"""Knowledge retrieval: query embedding, vector search and PostgreSQL validation.

The vector store is a derived index and may be stale (deleted documents, failed re-indexing,
a different embedding model). Every hit is therefore re-validated against the canonical
``document_chunks`` rows, and the returned sources are built exclusively from PostgreSQL data,
never from vector metadata.

This module is framework-agnostic so Milestone 3 (pipeline generation) can reuse it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.types import (
    EmbeddingError,
    EmbeddingProvider,
    KnowledgeError,
    RetrievalDiagnostics,
    RetrievalResult,
    RetrievedSource,
    VectorHit,
    VectorStore,
    VectorStoreError,
)
from app.models.knowledge import DocumentChunk, KnowledgeDocument

logger = logging.getLogger(__name__)

# Upper bound on candidates requested from the vector store regardless of top_k/oversample.
MAX_CANDIDATES = 50


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 3)


def _parse_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        return None


class KnowledgeRetriever:
    """Retrieves validated, ranked, budget-limited sources for a question."""

    def __init__(
        self,
        embeddings: EmbeddingProvider,
        vector_store: VectorStore,
        *,
        default_top_k: int,
        max_top_k: int,
        min_similarity: float,
        max_context_chars: int,
        question_max_chars: int,
        oversample: int = 3,
    ) -> None:
        if max_top_k < 1:
            raise ValueError("max_top_k must be >= 1")
        if max_context_chars < 1:
            raise ValueError("max_context_chars must be >= 1")
        self._embeddings = embeddings
        self._vector_store = vector_store
        self._default_top_k = max(1, min(default_top_k, max_top_k))
        self._max_top_k = max_top_k
        self._min_similarity = min_similarity
        self._max_context_chars = max_context_chars
        self._question_max_chars = question_max_chars
        self._oversample = max(1, oversample)

    @property
    def min_similarity(self) -> float:
        return self._min_similarity

    def _validate_question(self, question: str) -> str:
        cleaned = question.strip()
        if not cleaned:
            raise KnowledgeError("invalid_question", "The question must not be empty.")
        if len(cleaned) > self._question_max_chars:
            raise KnowledgeError(
                "question_too_long",
                f"The question must be at most {self._question_max_chars} characters.",
            )
        return cleaned

    def _clamp_top_k(self, top_k: int | None) -> int:
        value = self._default_top_k if top_k is None else top_k
        return max(1, min(value, self._max_top_k))

    def _empty_result(self, query: str, top_k: int) -> RetrievalResult:
        return RetrievalResult(
            query=query,
            sources=[],
            diagnostics=RetrievalDiagnostics(
                top_k=top_k,
                min_similarity=self._min_similarity,
                candidates=0,
                discarded_stale=0,
                discarded_low_similarity=0,
                discarded_context_budget=0,
                returned=0,
                embedding_ms=0.0,
                search_ms=0.0,
                validation_ms=0.0,
            ),
        )

    async def _embed(self, query: str) -> list[float]:
        try:
            return await asyncio.to_thread(self._embeddings.embed_query, query)
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError("embedding_failed") from exc

    async def _search(
        self,
        workspace_id: UUID,
        vector: list[float],
        limit: int,
        document_filter: list[str] | None,
    ) -> list[VectorHit]:
        try:
            return await asyncio.to_thread(
                self._vector_store.query, str(workspace_id), vector, limit, document_filter
            )
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("vector_store_error") from exc

    async def retrieve(
        self,
        session: AsyncSession,
        question: str,
        *,
        workspace_id: UUID,
        document_ids: Sequence[UUID] | None = None,
        top_k: int | None = None,
    ) -> RetrievalResult:
        """Workspace-scoped retrieval. A hit is returned only if the vector store *and*
        PostgreSQL both place the chunk in ``workspace_id`` (architecture D26)."""
        query = self._validate_question(question)
        k = self._clamp_top_k(top_k)

        if document_ids is not None and len(document_ids) == 0:
            logger.info("knowledge.retrieval.empty_filter", extra={"top_k": k})
            return self._empty_result(query, k)

        allowed_documents: set[UUID] | None = set(document_ids) if document_ids else None
        document_filter = [str(i) for i in document_ids] if document_ids else None

        start = time.perf_counter()
        vector = await self._embed(query)
        embedding_ms = _elapsed_ms(start)

        start = time.perf_counter()
        limit = min(k * self._oversample, MAX_CANDIDATES)
        hits = await self._search(workspace_id, vector, limit, document_filter)
        search_ms = _elapsed_ms(start)

        start = time.perf_counter()
        hit_chunk_ids: list[UUID | None] = [_parse_uuid(hit.chunk_id) for hit in hits]
        wanted = {cid for cid in hit_chunk_ids if cid is not None}
        rows: dict[UUID, tuple[DocumentChunk, KnowledgeDocument]] = {}
        if wanted:
            stmt = (
                select(DocumentChunk, KnowledgeDocument)
                .join(KnowledgeDocument, DocumentChunk.document_id == KnowledgeDocument.id)
                .where(
                    DocumentChunk.id.in_(wanted),
                    DocumentChunk.workspace_id == workspace_id,
                    KnowledgeDocument.workspace_id == workspace_id,
                    KnowledgeDocument.status == "indexed",
                    DocumentChunk.embedding_model == self._embeddings.model_id,
                )
            )
            if allowed_documents is not None:
                stmt = stmt.where(KnowledgeDocument.id.in_(allowed_documents))
            result = await session.execute(stmt)
            for chunk, document in result.all():
                rows[chunk.id] = (chunk, document)

        discarded_stale = 0
        discarded_low_similarity = 0
        seen: set[UUID] = set()
        valid: list[tuple[VectorHit, DocumentChunk, KnowledgeDocument]] = []
        for hit, chunk_id in zip(hits, hit_chunk_ids, strict=True):
            row = rows.get(chunk_id) if chunk_id is not None else None
            if row is None or row[0].vector_id != hit.vector_id:
                discarded_stale += 1
                continue
            if hit.similarity < self._min_similarity:
                discarded_low_similarity += 1
                continue
            if row[0].id in seen:
                continue
            seen.add(row[0].id)
            valid.append((hit, row[0], row[1]))

        valid.sort(key=lambda item: item[0].similarity, reverse=True)
        ranked = valid[:k]

        discarded_context_budget = 0
        used_chars = 0
        sources: list[RetrievedSource] = []
        for hit, chunk, document in ranked:
            content = chunk.content
            if used_chars + len(content) > self._max_context_chars:
                if sources:
                    discarded_context_budget += 1
                    continue
                content = content[: self._max_context_chars]
            used_chars += len(content)
            sources.append(
                RetrievedSource(
                    source_id=f"S{len(sources) + 1}",
                    chunk_id=chunk.id,
                    document_id=document.id,
                    document_name=document.name,
                    original_filename=document.original_filename,
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    section_path=tuple(chunk.section_path or ()),
                    content=content,
                    similarity=float(hit.similarity),
                )
            )
        validation_ms = _elapsed_ms(start)

        diagnostics = RetrievalDiagnostics(
            top_k=k,
            min_similarity=self._min_similarity,
            candidates=len(hits),
            discarded_stale=discarded_stale,
            discarded_low_similarity=discarded_low_similarity,
            discarded_context_budget=discarded_context_budget,
            returned=len(sources),
            embedding_ms=embedding_ms,
            search_ms=search_ms,
            validation_ms=validation_ms,
        )
        # Counts and durations only: never the question or chunk text.
        logger.info(
            "knowledge.retrieval.completed",
            extra={
                "top_k": k,
                "candidates": diagnostics.candidates,
                "discarded_stale": discarded_stale,
                "discarded_low_similarity": discarded_low_similarity,
                "discarded_context_budget": discarded_context_budget,
                "returned": diagnostics.returned,
                "filtered": allowed_documents is not None,
                "embedding_ms": embedding_ms,
                "search_ms": search_ms,
                "validation_ms": validation_ms,
            },
        )
        return RetrievalResult(query=query, sources=sources, diagnostics=diagnostics)
