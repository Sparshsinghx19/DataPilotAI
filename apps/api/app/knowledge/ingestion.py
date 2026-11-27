"""Document ingestion lifecycle: uploaded → extracting → extracted → chunking → indexing → indexed.

Consistency strategy (PostgreSQL and ChromaDB cannot share a transaction):

1. Each stage transition is committed, so progress survives and is visible to the UI.
2. Indexing builds canonical chunk rows inside one open transaction, upserts the vectors
   (deterministic ids → idempotent), verifies the vector count, and only then commits the
   chunks together with ``status='indexed'``. A document is never reported as indexed unless
   both stores agree.
3. Any failure rolls back the chunk rows, removes the document's vectors (compensation), and
   records ``status='failed'`` with a sanitised ``error_code`` and ``error_stage``. Re-index
   restarts from a clean slate.
4. Retrieval re-validates every vector hit against PostgreSQL, so orphaned vectors (e.g. a
   crash between upsert and commit) can never surface as citations.
5. On startup, documents left mid-pipeline are marked ``failed / processing_interrupted`` and
   documents left in ``deleting`` are deleted again (``reconcile_on_startup``).

All work runs through ``IngestionRunner``, which serialises it with one lock: local ChromaDB
must have a single writer, and embedding is CPU-bound.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.knowledge.chunking import chunk_blocks
from app.knowledge.extraction import extract_document
from app.knowledge.storage import DocumentStorage
from app.knowledge.types import (
    IN_PROGRESS_STATUSES,
    ChunkDraft,
    EmbeddingProvider,
    ExtractedDocument,
    ExtractionLimits,
    KnowledgeError,
    VectorRecord,
    VectorStore,
    chunk_uuid,
)
from app.models.knowledge import DocumentChunk, KnowledgeDocument
from app.services.quotas import count_chunks, lock_workspace

logger = logging.getLogger(__name__)

# Rows embedded per batch handed to the provider (which batches internally as well).
EMBED_SLICE = 256


@dataclass(frozen=True)
class IngestionConfig:
    chunk_size_tokens: int
    chunk_overlap_tokens: int
    chunk_min_tokens: int
    extraction: ExtractionLimits
    # Workspace quota on stored chunks (None: unlimited, e.g. tooling).
    max_workspace_chunks: int | None = None


class _Aborted(Exception):
    """The document was deleted (or is being deleted) while it was being processed."""


class IngestionPipeline:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        storage: DocumentStorage,
        embeddings: EmbeddingProvider,
        vector_store: VectorStore,
        config: IngestionConfig,
    ) -> None:
        self._sessions = session_factory
        self._storage = storage
        self._embeddings = embeddings
        self._vectors = vector_store
        self._config = config

    # ---------------------------------------------------------------- state helpers
    async def _set_status(self, document_id: UUID, status: str, **fields: Any) -> None:
        async with self._sessions() as session:
            current = await session.scalar(
                select(KnowledgeDocument.status).where(KnowledgeDocument.id == document_id)
            )
            if current is None or current == "deleting":
                raise _Aborted
            result = await session.execute(
                update(KnowledgeDocument)
                .where(
                    KnowledgeDocument.id == document_id,
                    KnowledgeDocument.status != "deleting",
                )
                .values(status=status, updated_at=datetime.now(UTC), **fields)
            )
            if not getattr(result, "rowcount", 1):
                # A concurrent DELETE won between the read and this write.
                await session.rollback()
                raise _Aborted
            await session.commit()

    async def _mark_failed(self, document_id: UUID, code: str, stage: str) -> None:
        try:
            async with self._sessions() as session:
                workspace_id = await session.scalar(
                    select(KnowledgeDocument.workspace_id).where(
                        KnowledgeDocument.id == document_id
                    )
                )
            if workspace_id is not None:
                await asyncio.to_thread(
                    self._vectors.delete_document, str(workspace_id), str(document_id)
                )
        except Exception:
            logger.warning(
                "Vector cleanup after failure did not complete",
                extra={"document_id": str(document_id)},
            )
        try:
            async with self._sessions() as session:
                await session.execute(
                    delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
                )
                await session.execute(
                    update(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.id == document_id,
                        KnowledgeDocument.status != "deleting",
                    )
                    .values(
                        status="failed",
                        error_code=code,
                        error_stage=stage,
                        chunk_count=0,
                        indexed_at=None,
                        updated_at=datetime.now(UTC),
                    )
                )
                await session.commit()
        except Exception:
            logger.exception(
                "Could not record ingestion failure", extra={"document_id": str(document_id)}
            )

    # ---------------------------------------------------------------- pipeline
    async def process(self, document_id: UUID) -> None:
        started = time.perf_counter()
        stage = "extracting"
        try:
            async with self._sessions() as session:
                document = await session.get(KnowledgeDocument, document_id)
                if document is None or document.status == "deleting":
                    return
                storage_key, extension = document.storage_key, document.file_extension
                workspace_id = str(document.workspace_id)

            await self._set_status(
                document_id, "extracting", error_code=None, error_stage=None, chunk_count=0
            )
            extracted = await self._extract(storage_key, extension)
            effective_size = await self._effective_chunk_size()
            await self._set_status(
                document_id,
                "extracted",
                page_count=extracted.page_count,
                char_count=extracted.char_count,
                extraction_metadata={
                    **extracted.metadata,
                    "chunking": {
                        "chunk_size_tokens": effective_size,
                        "configured_chunk_size_tokens": self._config.chunk_size_tokens,
                        "chunk_overlap_tokens": min(
                            self._config.chunk_overlap_tokens, effective_size // 2
                        ),
                    },
                },
            )

            stage = "chunking"
            await self._set_status(document_id, "chunking")
            drafts = await asyncio.to_thread(
                chunk_blocks,
                extracted.blocks,
                self._embeddings,
                chunk_size=effective_size,
                overlap=min(self._config.chunk_overlap_tokens, effective_size // 2),
                min_tokens=min(self._config.chunk_min_tokens, effective_size),
            )
            if not drafts:
                raise KnowledgeError("document_empty")

            stage = "indexing"
            await self._set_status(document_id, "indexing")
            await self._index(document_id, workspace_id, drafts)
            logger.info(
                "Document indexed",
                extra={
                    "document_id": str(document_id),
                    "chunk_count": len(drafts),
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
        except _Aborted:
            # The document is being deleted: remove anything this run may have written.
            try:
                await asyncio.to_thread(
                    self._vectors.delete_document, workspace_id, str(document_id)
                )
            except Exception:
                logger.warning(
                    "Vector cleanup after abort did not complete",
                    extra={"document_id": str(document_id)},
                )
            logger.info(
                "Ingestion aborted (document deleted)", extra={"document_id": str(document_id)}
            )
        except KnowledgeError as exc:
            logger.warning(
                "Ingestion failed",
                extra={"document_id": str(document_id), "error_code": exc.code, "stage": stage},
            )
            await self._mark_failed(document_id, exc.code, stage)
        except Exception:
            logger.exception(
                "Ingestion crashed", extra={"document_id": str(document_id), "stage": stage}
            )
            await self._mark_failed(document_id, "internal_error", stage)

    async def _extract(self, storage_key: str, extension: str) -> ExtractedDocument:
        if not await self._storage.exists(storage_key):
            raise KnowledgeError("file_missing")
        started = time.perf_counter()
        # Local backend: the real file; S3: a private temp download removed afterwards.
        async with self._storage.open_local(storage_key) as path:
            extracted = await asyncio.to_thread(
                extract_document, path, extension, self._config.extraction
            )
        logger.info(
            "Text extracted",
            extra={
                "blocks": len(extracted.blocks),
                "char_count": extracted.char_count,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return extracted

    async def _effective_chunk_size(self) -> int:
        """Never produce chunks longer than the embedding model can embed (it would silently
        truncate them, making the tail of every chunk unsearchable)."""
        load: Callable[[], None] | None = getattr(self._embeddings, "load", None)
        if load is not None:
            await asyncio.to_thread(load)
        limit = self._embeddings.max_input_tokens
        size = self._config.chunk_size_tokens
        if limit is not None:
            size = min(size, max(limit - 4, 16))  # headroom for special tokens
        return size

    async def _index(self, document_id: UUID, workspace_id: str, drafts: list[ChunkDraft]) -> None:
        model_id = self._embeddings.model_id
        await asyncio.to_thread(
            self._vectors.ensure_compatible, model_id, self._embeddings.dimension
        )
        # Clean slate for re-indexing: previous vectors are removed before new ones are written.
        await asyncio.to_thread(self._vectors.delete_document, workspace_id, str(document_id))

        async with self._sessions() as session:
            document = await session.get(KnowledgeDocument, document_id)
            if document is None or document.status == "deleting":
                raise _Aborted
            checksum, name, filename = (
                document.checksum_sha256,
                document.name,
                document.original_filename,
            )
            await session.execute(
                delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )

            embed_started = time.perf_counter()
            records: list[VectorRecord] = []
            for offset in range(0, len(drafts), EMBED_SLICE):
                batch = drafts[offset : offset + EMBED_SLICE]
                vectors = await asyncio.to_thread(
                    self._embeddings.embed_documents, [d.content for d in batch]
                )
                for draft, vector in zip(batch, vectors, strict=True):
                    chunk_id = chunk_uuid(document_id, checksum, model_id, draft.chunk_index)
                    session.add(
                        DocumentChunk(
                            id=chunk_id,
                            workspace_id=document.workspace_id,
                            document_id=document_id,
                            chunk_index=draft.chunk_index,
                            content=draft.content,
                            page_number=draft.page_number,
                            section_path=list(draft.section_path) or None,
                            char_count=draft.char_count,
                            token_count=draft.token_count,
                            embedding_model=model_id,
                            vector_id=str(chunk_id),
                        )
                    )
                    records.append(
                        VectorRecord(
                            vector_id=str(chunk_id),
                            workspace_id=workspace_id,
                            document_id=str(document_id),
                            chunk_id=str(chunk_id),
                            embedding=vector,
                            metadata=_vector_metadata(draft, name, filename, model_id),
                        )
                    )
            embed_ms = (time.perf_counter() - embed_started) * 1000
            if self._config.max_workspace_chunks is not None:
                # The document's previous chunks were deleted above in this transaction; the
                # workspace lock is held only from here to the commit below.
                await lock_workspace(session, document.workspace_id)
                existing = await count_chunks(session, document.workspace_id)
                if existing + len(records) > self._config.max_workspace_chunks:
                    await session.rollback()
                    raise KnowledgeError("chunk_quota_exceeded")
            await session.flush()

            upsert_started = time.perf_counter()
            await asyncio.to_thread(self._vectors.upsert, records)
            stored = await asyncio.to_thread(
                self._vectors.count_document, workspace_id, str(document_id)
            )
            if stored != len(records):
                raise KnowledgeError("index_inconsistent")

            current = await session.scalar(
                select(KnowledgeDocument.status).where(KnowledgeDocument.id == document_id)
            )
            if current == "deleting":
                raise _Aborted
            result = await session.execute(
                update(KnowledgeDocument)
                .where(
                    KnowledgeDocument.id == document_id,
                    KnowledgeDocument.status != "deleting",
                )
                .values(
                    status="indexed",
                    chunk_count=len(records),
                    embedding_model=model_id,
                    indexed_at=datetime.now(UTC),
                    error_code=None,
                    error_stage=None,
                    updated_at=datetime.now(UTC),
                )
            )
            if not getattr(result, "rowcount", 1):
                await session.rollback()
                raise _Aborted
            await session.commit()
            logger.info(
                "Vectors written",
                extra={
                    "document_id": str(document_id),
                    "vectors": len(records),
                    "embedding_ms": round(embed_ms, 1),
                    "upsert_ms": round((time.perf_counter() - upsert_started) * 1000, 1),
                },
            )


def _vector_metadata(
    draft: ChunkDraft, name: str, filename: str, model_id: str
) -> dict[str, str | int | float | bool]:
    metadata: dict[str, str | int | float | bool] = {
        "document_name": name,
        "original_filename": filename,
        "chunk_index": draft.chunk_index,
        "embedding_model": model_id,
        "section_path": " › ".join(draft.section_path),
    }
    if draft.page_number is not None:
        metadata["page_number"] = draft.page_number
    return metadata


class IngestionRunner:
    """Serialises ingestion and index mutations (single ChromaDB writer per process)."""

    def __init__(self, pipeline: IngestionPipeline, *, inline: bool = False) -> None:
        self.pipeline = pipeline
        self.lock = asyncio.Lock()
        self._inline = inline
        self._tasks: set[asyncio.Task[None]] = set()

    async def submit(self, document_id: UUID) -> None:
        """Process now (inline mode, used by tests) or in a background task."""
        if self._inline:
            await self._run(document_id)
            return
        task = asyncio.create_task(self._run(document_id), name=f"ingest-{document_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, document_id: UUID) -> None:
        async with self.lock:
            await self.pipeline.process(document_id)

    async def run_exclusive(self, operation: Callable[[], Coroutine[Any, Any, None]]) -> None:
        async with self.lock:
            await operation()

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await self.drain()


async def reconcile_on_startup(session_factory: async_sessionmaker[AsyncSession]) -> list[UUID]:
    """Mark interrupted documents as failed; return ids left in ``deleting`` for cleanup."""
    async with session_factory() as session:
        result = await session.execute(
            update(KnowledgeDocument)
            .where(KnowledgeDocument.status.in_(IN_PROGRESS_STATUSES))
            .values(
                status="failed",
                error_code="processing_interrupted",
                error_stage="startup",
                updated_at=datetime.now(UTC),
            )
        )
        pending_delete = list(
            await session.scalars(
                select(KnowledgeDocument.id).where(KnowledgeDocument.status == "deleting")
            )
        )
        await session.commit()
    interrupted = getattr(result, "rowcount", 0) or 0
    if interrupted or pending_delete:
        logger.warning(
            "Reconciled knowledge documents on startup",
            extra={"interrupted": interrupted, "pending_delete": len(pending_delete)},
        )
    return pending_delete


async def sweep_orphan_files(
    session_factory: async_sessionmaker[AsyncSession], storage: DocumentStorage
) -> int:
    """Startup sweep: remove leftover temp uploads and stored files that no document row
    references (e.g. a crash between the atomic file move and the database commit).

    Temp files are per host and always swept. Stored objects are swept only on the local
    backend: a shared bucket may hold an object another replica has uploaded but not yet
    committed, so S3 orphans are left to a bucket lifecycle rule (see saas-architecture.md).
    Safe only at startup, before uploads are accepted."""
    async with session_factory() as session:
        referenced = set(await session.scalars(select(KnowledgeDocument.storage_key)))

    tmp_dir = storage.objects.temp_dir

    def _sweep_tmp() -> list[str]:
        removed: list[str] = []
        if tmp_dir.is_dir():
            for part in [*tmp_dir.glob("*.part"), *tmp_dir.glob("*.download")]:
                part.unlink(missing_ok=True)
                removed.append("tmp")
        return removed

    orphans = await asyncio.to_thread(_sweep_tmp)
    if storage.objects.backend == "local":
        for key in await storage.list_document_keys():
            if key not in referenced:
                orphans.append(key)
                await storage.delete(key)
    if orphans:
        logger.warning("Removed orphaned upload files on startup", extra={"files": len(orphans)})
    return len(orphans)
