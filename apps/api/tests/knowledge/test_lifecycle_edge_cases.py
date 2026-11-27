"""Lifecycle edge cases: delete during ingestion, startup recovery, orphan sweeping, upload
races and limits, the cross-site header guard, busy re-index and vector-store failures."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.postgres import create_session_factory
from app.knowledge.ingestion import reconcile_on_startup, sweep_orphan_files
from app.knowledge.runtime import KnowledgeRuntime, build_knowledge_runtime
from app.knowledge.types import VectorRecord, VectorStoreError
from app.main import create_app
from app.models.knowledge import DocumentChunk, KnowledgeDocument
from app.services.documents import finish_pending_deletions
from tests.auth_helpers import DEFAULT_WORKSPACE_ID
from tests.conftest import make_settings
from tests.knowledge.conftest import (
    CLIENT_HEADERS,
    Harness,
    make_sqlite_engine,
)
from tests.knowledge.fakes import HashingEmbeddings, InMemoryVectorStore, ScriptedLLM

DOC_MD = b"""# Standards

## Validation

Validate transaction amounts are positive before loading customer records.

## Loading

Load cleaned records into PostgreSQL using batched inserts.
"""

POLICY_MD = b"""# Customer Transaction Validation Policy

## Pre-load checks

Before loading customer transaction records into PostgreSQL, validate that every
transaction amount is positive, that transaction identifiers are unique, and that each
customer identifier exists in the customer master table.
"""

QUESTION = "What validation checks should I perform before loading customer transaction records?"


# ------------------------------------------------------------------------------ helpers
def _sessions(harness: Harness) -> async_sessionmaker[AsyncSession]:
    return harness.runtime.runner.pipeline._sessions


async def _document(harness: Harness, document_id: UUID) -> KnowledgeDocument | None:
    async with _sessions(harness)() as session:
        return await session.get(KnowledgeDocument, document_id)


async def _chunk_count(harness: Harness, document_id: UUID) -> int:
    async with _sessions(harness)() as session:
        return (
            await session.scalar(
                select(func.count())
                .select_from(DocumentChunk)
                .where(DocumentChunk.document_id == document_id)
            )
            or 0
        )


async def _force_status(harness: Harness, document_id: UUID, status: str) -> None:
    async with _sessions(harness)() as session:
        await session.execute(
            update(KnowledgeDocument)
            .where(KnowledgeDocument.id == document_id)
            .values(status=status)
        )
        await session.commit()


def _stored_files(settings_storage: Path) -> list[Path]:
    files: list[Path] = []
    for documents in (
        settings_storage / "documents",
        settings_storage / "ws" / str(DEFAULT_WORKSPACE_ID) / "documents",
    ):
        files.extend(documents.glob("*/original.*") if documents.is_dir() else [])
    return sorted(files)


def _upload_ok(harness: Harness, name: str = "doc.md", data: bytes = DOC_MD) -> UUID:
    response = harness.upload(name, data)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "indexed"
    return UUID(response.json()["id"])


def _multipart_stream(total_payload: int, chunk: int = 16 * 1024) -> tuple[Iterator[bytes], str]:
    boundary = "edgecaseboundary"
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="big.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()

    def gen() -> Iterator[bytes]:
        yield head
        remaining = total_payload
        while remaining > 0:
            size = min(chunk, remaining)
            yield b"a" * size
            remaining -= size
        yield tail

    return gen(), f"multipart/form-data; boundary={boundary}"


# ------------------------------------------------------- 1. delete while ingestion in flight
def test_delete_during_inflight_ingestion_leaves_nothing_behind(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = _upload_ok(harness)
    harness.run(_force_status(harness, document_id, "uploaded"))

    entered = threading.Event()
    release = threading.Event()
    original = harness.embeddings.embed_documents

    def blocking_embed(texts: Sequence[str]) -> list[list[float]]:
        entered.set()
        assert release.wait(10), "test never released the embedding call"
        return original(texts)

    monkeypatch.setattr(harness.embeddings, "embed_documents", blocking_embed)

    async def _start() -> asyncio.Task[None]:
        return asyncio.create_task(harness.runtime.runner.pipeline.process(document_id))

    task = harness.run(_start())
    try:
        assert entered.wait(10), "pipeline never reached embedding"
        response = harness.client.delete(f"/api/v1/documents/{document_id}")
        assert response.status_code == 204
    finally:
        release.set()

    async def _finish() -> None:
        await task

    harness.run(_finish())

    assert harness.run(_document(harness, document_id)) is None
    assert harness.run(_chunk_count(harness, document_id)) == 0
    assert harness.vectors.count_document(harness.workspace_id, str(document_id)) == 0
    assert harness.vectors.count() == 0
    assert _stored_files(harness.settings.storage_dir) == []
    assert harness.client.get(f"/api/v1/documents/{document_id}").status_code == 404


# ------------------------------------------------------------- 2. startup finishes deletions
@contextmanager
def _seeded_harness(
    settings: Any,
    seed: Callable[[async_sessionmaker[AsyncSession], InMemoryVectorStore], Any],
) -> Iterator[Harness]:
    from fastapi.testclient import TestClient

    engine = make_sqlite_engine()
    vectors = InMemoryVectorStore()
    embeddings = HashingEmbeddings()
    llm = ScriptedLLM()
    box: dict[str, KnowledgeRuntime] = {}
    asyncio.run(seed(create_session_factory(engine), vectors))

    def factory(s: Any, sessions: async_sessionmaker[Any]) -> KnowledgeRuntime:
        box["runtime"] = build_knowledge_runtime(
            s,
            sessions,
            embeddings=embeddings,
            vector_store=vectors,
            llm=llm,
            inline_ingestion=True,
        )
        return box["runtime"]

    app = create_app(settings, engine_factory=lambda _: engine, knowledge_factory=factory)
    with TestClient(app, headers=CLIENT_HEADERS) as client:
        harness = Harness(client, settings, engine, llm, vectors, embeddings, box)
        harness.start()
        yield harness


async def _seed_document(
    sessions: async_sessionmaker[AsyncSession],
    vectors: InMemoryVectorStore,
    storage_dir: Path,
    *,
    status: str,
    with_file: bool = True,
) -> UUID:
    document_id = uuid4()
    hex_dir = uuid4().hex
    key = f"documents/{hex_dir}/original.md"
    if with_file:
        path = storage_dir / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(DOC_MD)
    chunk_id = uuid4()
    async with sessions() as session:
        session.add(
            KnowledgeDocument(
                id=document_id,
                workspace_id=DEFAULT_WORKSPACE_ID,
                name="seeded",
                original_filename="seeded.md",
                storage_key=key,
                content_type="text/markdown",
                file_extension="md",
                file_size_bytes=len(DOC_MD),
                checksum_sha256=uuid4().hex + uuid4().hex,
                status=status,
                chunk_count=1,
            )
        )
        await session.flush()
        session.add(
            DocumentChunk(
                id=chunk_id,
                workspace_id=DEFAULT_WORKSPACE_ID,
                document_id=document_id,
                chunk_index=0,
                content="seeded chunk",
                char_count=12,
                token_count=2,
                embedding_model="test/hashing-256",
                vector_id=str(chunk_id),
            )
        )
        await session.commit()
    vectors.upsert(
        [
            VectorRecord(
                vector_id=str(chunk_id),
                workspace_id=str(DEFAULT_WORKSPACE_ID),
                document_id=str(document_id),
                chunk_id=str(chunk_id),
                embedding=[0.1] * 256,
                metadata={"document_name": "seeded"},
            )
        ]
    )
    return document_id


@pytest.mark.reconcile
def test_startup_completes_pending_deletions(harness_settings: Any) -> None:
    ids: dict[str, UUID] = {}

    async def seed(
        sessions: async_sessionmaker[AsyncSession], vectors: InMemoryVectorStore
    ) -> None:
        ids["deleting"] = await _seed_document(
            sessions, vectors, harness_settings.storage_dir, status="deleting"
        )
        ids["keep"] = await _seed_document(
            sessions, vectors, harness_settings.storage_dir, status="indexed"
        )

    with _seeded_harness(harness_settings, seed) as harness:
        assert harness.run(_document(harness, ids["deleting"])) is None
        assert harness.run(_chunk_count(harness, ids["deleting"])) == 0
        assert harness.vectors.count_document(harness.workspace_id, str(ids["deleting"])) == 0
        # Untouched neighbour.
        kept = harness.run(_document(harness, ids["keep"]))
        assert kept is not None
        assert kept.status == "indexed"
        assert harness.vectors.count_document(harness.workspace_id, str(ids["keep"])) == 1
        assert len(_stored_files(harness.settings.storage_dir)) == 1
        assert harness.client.get("/api/v1/documents").json()["total"] == 1


def test_finish_pending_deletions_direct(harness: Harness) -> None:
    document_id = _upload_ok(harness)
    harness.run(_force_status(harness, document_id, "deleting"))

    async def _run() -> None:
        returned = await reconcile_on_startup(_sessions(harness))
        assert returned == [document_id]
        async with _sessions(harness)() as session:
            await finish_pending_deletions(session, harness.runtime, returned)

    harness.run(_run())

    assert harness.run(_document(harness, document_id)) is None
    assert harness.run(_chunk_count(harness, document_id)) == 0
    assert harness.vectors.count() == 0
    assert _stored_files(harness.settings.storage_dir) == []


# ----------------------------------------------------------------- 3. orphan file sweeping
def test_sweep_orphan_files_removes_only_unreferenced_files(harness: Harness) -> None:
    document_id = _upload_ok(harness)
    storage_dir = harness.settings.storage_dir
    (kept_file,) = _stored_files(storage_dir)

    tmp_dir = storage_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stray_parts = [tmp_dir / "a.part", tmp_dir / "b.part"]
    for part in stray_parts:
        part.write_bytes(b"partial")
    unrelated = tmp_dir / "keep.txt"
    unrelated.write_bytes(b"not a part file")

    orphan_dir = storage_dir / "documents" / uuid4().hex
    orphan_dir.mkdir(parents=True)
    orphan = orphan_dir / "original.md"
    orphan.write_bytes(b"# orphan")

    removed = harness.run(sweep_orphan_files(_sessions(harness), harness.runtime.storage))

    assert removed == 3
    assert not any(part.exists() for part in stray_parts)
    assert not orphan.exists()
    assert not orphan_dir.exists()
    assert unrelated.exists()
    assert kept_file.exists()
    assert harness.run(_document(harness, document_id)) is not None


# ------------------------------------------------------ 4. duplicate race (IntegrityError)
def test_duplicate_upload_race_returns_409_and_removes_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = harness.upload("a.md", DOC_MD).json()
    assert len(_stored_files(harness.settings.storage_dir)) == 1

    original_scalar = AsyncSession.scalar
    calls = {"n": 0}

    async def missing_precheck(self: AsyncSession, statement: Any, *args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # the duplicate pre-check "misses" (concurrent upload won the race)
        return await original_scalar(self, statement, *args, **kw)

    monkeypatch.setattr(AsyncSession, "scalar", missing_precheck)

    response = harness.upload("b.md", DOC_MD)

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "document_duplicate"
    assert error["details"][0]["message"] == first["id"]
    assert calls["n"] >= 2  # the IntegrityError branch re-queried
    assert len(_stored_files(harness.settings.storage_dir)) == 1  # second copy removed
    assert list((harness.settings.storage_dir / "tmp").glob("*.part")) == []
    monkeypatch.undo()
    assert harness.client.get("/api/v1/documents").json()["total"] == 1


# ------------------------------------------------- 5. chunked oversized upload, no length
@pytest.mark.parametrize("payload_bytes", [5_000, 1_300_000], ids=["service_limit", "body_limit"])
def test_chunked_oversized_upload_without_content_length(
    tmp_path: Path, payload_bytes: int
) -> None:
    from tests.knowledge.conftest import build_harness

    settings = make_settings(storage_dir=tmp_path / "s", document_max_bytes=2048)
    generator = iter(build_harness(settings))
    harness = next(generator)  # keep the generator alive: closing it stops the app
    try:
        body, content_type = _multipart_stream(payload_bytes)
        request = harness.client.build_request(
            "POST",
            "/api/v1/documents",
            content=body,
            headers={"content-type": content_type},
        )
        assert "content-length" not in request.headers
        assert request.headers.get("transfer-encoding") == "chunked"

        response = harness.client.send(request)

        assert response.status_code == 413, response.text
        assert response.json()["error"]["code"] == "file_too_large"
        assert _stored_files(settings.storage_dir) == []
        tmp = settings.storage_dir / "tmp"
        assert not tmp.exists() or list(tmp.glob("*.part")) == []
        assert harness.client.get("/api/v1/documents").json()["total"] == 0
    finally:
        generator.close()  # type: ignore[attr-defined]


# ---------------------------------------------------------- 6. missing client header guard
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "/api/v1/documents/{id}"),
        ("POST", "/api/v1/documents/{id}/reindex"),
        ("POST", "/api/v1/knowledge/query"),
        ("POST", "/api/v1/knowledge/conversations"),
        ("DELETE", "/api/v1/knowledge/conversations/{id}"),
    ],
)
def test_missing_client_header_is_rejected_with_403(
    harness: Harness, method: str, path: str
) -> None:
    document_id = _upload_ok(harness)
    harness.client.headers.pop("X-DataPilot-Client")
    url = path.format(id=document_id)
    kwargs: dict[str, Any] = {"json": {"question": "hello?"}} if method == "POST" else {}

    response = harness.client.request(method, url, **kwargs)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "client_header_required"
    # Nothing was executed.
    harness.client.headers["X-DataPilot-Client"] = "web"
    assert harness.run(_document(harness, document_id)) is not None
    assert harness.vectors.count_document(harness.workspace_id, str(document_id)) > 0


def test_cross_site_upload_without_header_is_rejected_before_parsing(harness: Harness) -> None:
    harness.client.headers.pop("X-DataPilot-Client")

    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("evil.md", DOC_MD, "text/markdown")},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "client_header_required"
    harness.client.headers["X-DataPilot-Client"] = "web"
    assert _stored_files(harness.settings.storage_dir) == []
    assert harness.client.get("/api/v1/documents").json()["total"] == 0


# ------------------------------------------------------------------ 7. re-index while busy
@pytest.mark.parametrize("status", ["uploaded", "extracting", "chunking", "indexing", "deleting"])
def test_reindex_while_busy_returns_409(harness: Harness, status: str) -> None:
    document_id = _upload_ok(harness)
    harness.run(_force_status(harness, document_id, status))
    calls_before = harness.embeddings.document_calls

    response = harness.client.post(f"/api/v1/documents/{document_id}/reindex")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "document_busy"
    assert harness.embeddings.document_calls == calls_before  # nothing was scheduled
    document = harness.run(_document(harness, document_id))
    assert document is not None
    assert document.status == status


# ---------------------------------------------------- 8. vector-store failure during DELETE
def test_vector_store_failure_during_delete_is_retryable(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = _upload_ok(harness)
    original_delete = harness.vectors.delete_document
    failing = {"on": True}

    def flaky_delete(workspace_id: str, doc_id: str) -> None:
        if failing["on"]:
            raise VectorStoreError("vector_store_unavailable")
        original_delete(workspace_id, doc_id)

    monkeypatch.setattr(harness.vectors, "delete_document", flaky_delete)

    response = harness.client.delete(f"/api/v1/documents/{document_id}")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "vector_store_unavailable"
    document = harness.run(_document(harness, document_id))
    assert document is not None
    assert document.status == "failed"
    assert document.error_stage == "deleting"
    assert document.error_code == "vector_store_unavailable"
    assert len(_stored_files(harness.settings.storage_dir)) == 1  # file kept for the retry

    failing["on"] = False
    retry = harness.client.delete(f"/api/v1/documents/{document_id}")

    assert retry.status_code == 204
    assert harness.run(_document(harness, document_id)) is None
    assert harness.run(_chunk_count(harness, document_id)) == 0
    assert harness.vectors.count() == 0
    assert _stored_files(harness.settings.storage_dir) == []


# --------------------------------------------------------------------- 9. file_missing path
def test_reindex_with_missing_file_fails_with_file_missing(harness: Harness) -> None:
    document_id = _upload_ok(harness)
    (stored,) = _stored_files(harness.settings.storage_dir)
    stored.unlink()

    response = harness.client.post(f"/api/v1/documents/{document_id}/reindex")

    assert response.status_code == 202, response.text
    document = harness.run(_document(harness, document_id))
    assert document is not None
    assert document.status == "failed"
    assert document.error_code == "file_missing"
    assert document.error_stage == "extracting"
    assert document.chunk_count == 0
    assert harness.run(_chunk_count(harness, document_id)) == 0
    assert harness.vectors.count_document(harness.workspace_id, str(document_id)) == 0


# ------------------------------------------------------------------ 10. index_inconsistent
def test_index_inconsistent_commits_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(harness.vectors, "count_document", lambda _workspace_id, _document_id: 0)

    response = harness.upload("doc.md", DOC_MD)

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "failed"
    assert body["error_code"] == "index_inconsistent"
    document_id = UUID(body["id"])
    document = harness.run(_document(harness, document_id))
    assert document is not None
    assert document.error_stage == "indexing"
    assert document.chunk_count == 0
    assert harness.run(_chunk_count(harness, document_id)) == 0
    assert len(harness.vectors.records) == 0  # compensation removed the upserted vectors


# --------------------------------------------------- unvalidated citation-like markers
def test_range_style_citation_markers_never_reach_the_answer(harness: Harness) -> None:
    harness.upload("policy.md", POLICY_MD)
    harness.llm.queue("Amounts must be positive [S1-S3]. Ids are unique [S1, S2] [S1]")

    response = harness.client.post("/api/v1/knowledge/query", json={"question": QUESTION})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "answered"
    assert "[S1]" in body["answer"]
    assert "[S1-S3]" not in body["answer"]
    assert not re.search(r"\[S\d+\s*[-,]", body["answer"])
    assert [c["source_id"] for c in body["citations"]] == ["S1"]
