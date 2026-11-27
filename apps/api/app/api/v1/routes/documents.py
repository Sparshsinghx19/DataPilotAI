"""Knowledge document management endpoints."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status

from app.api.deps import (
    DbSessionDep,
    KnowledgeRuntimeDep,
    WorkspaceDep,
    WritableWorkspaceDep,
    rate_limit,
)
from app.knowledge.types import DocumentStatus
from app.schemas.errors import ErrorResponse
from app.schemas.knowledge import DocumentListResponse, DocumentResponse
from app.services import documents as service

router = APIRouter(prefix="/documents", tags=["documents"])

_UPLOAD_READ_BYTES = 1024 * 1024
_ERRORS: dict[int | str, dict[str, object]] = {
    400: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    413: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


async def _iter_upload(upload: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await upload.read(_UPLOAD_READ_BYTES):
        yield chunk


@router.post(
    "",
    response_model=DocumentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a PDF, Markdown or text document for indexing",
    dependencies=[rate_limit("upload")],
    responses=_ERRORS,
)
async def upload_document_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    ctx: WritableWorkspaceDep,
    file: Annotated[UploadFile, File(description="PDF, .md/.markdown or .txt file")],
    name: Annotated[str | None, Form(max_length=255)] = None,
) -> DocumentResponse:
    try:
        return await service.upload_document(
            session, runtime, ctx, _iter_upload(file), filename=file.filename, name=name
        )
    finally:
        await file.close()


@router.get("", response_model=DocumentListResponse, summary="List documents")
async def list_documents_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
) -> DocumentListResponse:
    return await service.list_documents(
        session, ctx, limit=limit, offset=offset, status=status_filter
    )


@router.get(
    "/{document_id}", response_model=DocumentResponse, summary="Get a document", responses=_ERRORS
)
async def get_document_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, document_id: UUID
) -> DocumentResponse:
    return DocumentResponse.from_model(await service.get_document_or_404(session, ctx, document_id))


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document, its chunks, vectors and stored file",
    responses=_ERRORS,
)
async def delete_document_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    ctx: WritableWorkspaceDep,
    document_id: UUID,
) -> Response:
    await service.delete_document(session, runtime, ctx, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{document_id}/reindex",
    response_model=DocumentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-extract, re-chunk and re-embed a document (idempotent)",
    dependencies=[rate_limit("reindex")],
    responses=_ERRORS,
)
async def reindex_document_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    ctx: WritableWorkspaceDep,
    document_id: UUID,
) -> DocumentResponse:
    return await service.reindex_document(session, runtime, ctx, document_id)
