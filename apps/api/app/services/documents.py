"""Document management: upload registration, listing, deletion and re-indexing.

Framework-agnostic: the route passes the upload as an async byte iterator.
"""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.knowledge.runtime import KnowledgeRuntime
from app.knowledge.storage import sanitize_display_filename
from app.knowledge.types import IN_PROGRESS_STATUSES, DocumentStatus
from app.models.knowledge import DocumentChunk, KnowledgeDocument
from app.schemas.errors import ErrorDetail
from app.schemas.knowledge import DocumentListResponse, DocumentResponse

logger = logging.getLogger(__name__)


def _clean_display_name(name: str | None) -> str:
    """User-chosen display name: keeps slashes, drops control characters, caps length."""
    if not name:
        return ""
    printable = "".join(ch for ch in unicodedata.normalize("NFC", name) if ch.isprintable())
    return " ".join(printable.split())[:255]


def _duplicate_error(existing_id: UUID) -> AppError:
    return AppError(
        "This document has already been uploaded.",
        code="document_duplicate",
        status_code=409,
        details=[ErrorDetail(field="document_id", message=str(existing_id), type="duplicate_of")],
    )


async def get_document_or_404(session: AsyncSession, document_id: UUID) -> KnowledgeDocument:
    document = await session.get(KnowledgeDocument, document_id)
    if document is None:
        raise AppError("Document not found.", code="document_not_found", status_code=404)
    return document


async def upload_document(
    session: AsyncSession,
    runtime: KnowledgeRuntime,
    chunks: AsyncIterator[bytes],
    *,
    filename: str | None,
    name: str | None,
) -> DocumentResponse:
    """Store the file, register it, and schedule processing.

    Duplicate policy: identical content (same SHA-256) is rejected with 409
    ``document_duplicate`` pointing at the existing document; re-index that one instead.
    """
    display_filename = sanitize_display_filename(filename)
    stored = await runtime.storage.save_stream(
        chunks, filename=display_filename, max_bytes=runtime.settings.document_max_bytes
    )
    try:
        existing = await session.scalar(
            select(KnowledgeDocument.id).where(KnowledgeDocument.checksum_sha256 == stored.sha256)
        )
        if existing is not None:
            raise _duplicate_error(existing)

        display_name = _clean_display_name(name) or display_filename
        document = KnowledgeDocument(
            name=display_name,
            original_filename=display_filename,
            storage_key=stored.storage_key,
            content_type=stored.content_type,
            file_extension=stored.extension,
            file_size_bytes=stored.size_bytes,
            checksum_sha256=stored.sha256,
            status="uploaded",
        )
        session.add(document)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = await session.scalar(
                select(KnowledgeDocument.id).where(
                    KnowledgeDocument.checksum_sha256 == stored.sha256
                )
            )
            if existing is not None:
                raise _duplicate_error(existing) from None
            raise
    except BaseException:
        # Includes cancellation: never leave an unregistered file behind.
        await asyncio.shield(runtime.storage.delete(stored.storage_key))
        raise

    logger.info(
        "Document uploaded",
        extra={
            "document_id": str(document.id),
            "extension": stored.extension,
            "size_bytes": stored.size_bytes,
        },
    )
    await runtime.runner.submit(document.id)
    await session.refresh(document)
    return DocumentResponse.from_model(document)


async def list_documents(
    session: AsyncSession, *, limit: int, offset: int, status: DocumentStatus | None
) -> DocumentListResponse:
    query = select(KnowledgeDocument)
    count_query = select(func.count()).select_from(KnowledgeDocument)
    if status is not None:
        query = query.where(KnowledgeDocument.status == status)
        count_query = count_query.where(KnowledgeDocument.status == status)
    total = await session.scalar(count_query) or 0
    rows = await session.scalars(
        query.order_by(KnowledgeDocument.created_at.desc(), KnowledgeDocument.id)
        .offset(offset)
        .limit(limit)
    )
    return DocumentListResponse(
        items=[DocumentResponse.from_model(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


async def delete_document(
    session: AsyncSession, runtime: KnowledgeRuntime, document_id: UUID
) -> None:
    """Mark ``deleting`` (stops in-flight ingestion), then remove vectors, file and rows.

    Idempotent. A vector-store failure leaves the document ``failed /
    vector_store_unavailable`` and the user retries DELETE; a crash mid-delete leaves it in
    ``deleting``, which startup reconciliation completes.
    """
    document = await get_document_or_404(session, document_id)
    storage_key = document.storage_key
    document.status = "deleting"
    await session.commit()

    async def _cleanup() -> None:
        try:
            await asyncio.to_thread(runtime.vector_store.delete_document, str(document_id))
        except Exception:
            fresh = await session.get(KnowledgeDocument, document_id)
            if fresh is not None:
                fresh.status = "failed"
                fresh.error_code = "vector_store_unavailable"
                fresh.error_stage = "deleting"
                await session.commit()
            raise
        await runtime.storage.delete(storage_key)
        await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
        await session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.id == document_id))
        await session.commit()

    # Not serialised behind the ingestion queue: a concurrent pipeline sees ``deleting`` at
    # its next guarded status write, aborts, and removes any vectors it wrote itself.
    await _cleanup()
    logger.info("Document deleted", extra={"document_id": str(document_id)})


async def finish_pending_deletions(
    session: AsyncSession, runtime: KnowledgeRuntime, document_ids: list[UUID]
) -> None:
    for document_id in document_ids:
        try:
            await delete_document(session, runtime, document_id)
        except Exception:
            logger.warning(
                "Pending deletion could not complete", extra={"document_id": str(document_id)}
            )


async def reindex_document(
    session: AsyncSession, runtime: KnowledgeRuntime, document_id: UUID
) -> DocumentResponse:
    document = await get_document_or_404(session, document_id)
    if document.status in IN_PROGRESS_STATUSES or document.status == "deleting":
        raise AppError(
            "The document is already being processed.", code="document_busy", status_code=409
        )
    result = await session.execute(
        update(KnowledgeDocument)
        .where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.status.in_(("indexed", "failed")),
        )
        .values(status="uploaded", error_code=None, error_stage=None)
    )
    if not getattr(result, "rowcount", 1):
        await session.rollback()
        raise AppError(
            "The document is already being processed.", code="document_busy", status_code=409
        )
    await session.commit()
    await runtime.runner.submit(document_id)
    await session.refresh(document)
    return DocumentResponse.from_model(document)
