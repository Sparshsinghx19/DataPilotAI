"""Dataset endpoints."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, UploadFile, status

from app.api.deps import (
    DbSessionDep,
    ObjectStorageDep,
    SettingsDep,
    WorkspaceDep,
    WritableWorkspaceDep,
    rate_limit,
)
from app.intelligence.models import Objective
from app.schemas.dataset import (
    DatasetListResponse,
    DatasetPreviewResponse,
    DatasetQualityResponse,
    DatasetResponse,
    DatasetSchemaResponse,
)
from app.schemas.pipeline import IntelligenceResponse
from app.services import pipelines as pipeline_service
from app.services.dataset import (
    get_dataset,
    get_dataset_preview,
    get_dataset_quality,
    get_dataset_schema,
    ingest_dataset,
    list_datasets,
)

router = APIRouter(prefix="/datasets", tags=["datasets"])

_UPLOAD_READ_BYTES = 1024 * 1024


async def _iter_upload(upload: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await upload.read(_UPLOAD_READ_BYTES):
        yield chunk


@router.post(
    "",
    response_model=DatasetResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and register a new CSV dataset",
    dependencies=[rate_limit("upload")],
)
async def upload_dataset_endpoint(
    session: DbSessionDep,
    ctx: WritableWorkspaceDep,
    settings: SettingsDep,
    storage: ObjectStorageDep,
    file: Annotated[UploadFile, File(description="CSV file to upload")],
    name: Annotated[str | None, Form(description="Optional custom dataset name")] = None,
) -> DatasetResponse:
    try:
        return await ingest_dataset(
            session,
            ctx,
            _iter_upload(file),
            filename=file.filename,
            content_type=file.content_type,
            dataset_name=name,
            settings=settings,
            storage=storage,
        )
    finally:
        await file.close()


@router.get(
    "",
    response_model=DatasetListResponse,
    summary="List registered datasets",
)
async def list_datasets_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DatasetListResponse:
    return await list_datasets(session, ctx, limit=limit, offset=offset)


@router.get(
    "/{dataset_id}",
    response_model=DatasetResponse,
    summary="Get dataset metadata by ID",
)
async def get_dataset_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
    ctx: WorkspaceDep,
) -> DatasetResponse:
    return await get_dataset(session, ctx, dataset_id)


@router.get(
    "/{dataset_id}/schema",
    response_model=DatasetSchemaResponse,
    summary="Get dataset column schema and inferred types",
)
async def get_dataset_schema_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
    ctx: WorkspaceDep,
) -> DatasetSchemaResponse:
    return await get_dataset_schema(session, ctx, dataset_id)


@router.get(
    "/{dataset_id}/quality",
    response_model=DatasetQualityResponse,
    summary="Get dataset data quality summary",
)
async def get_dataset_quality_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
    ctx: WorkspaceDep,
) -> DatasetQualityResponse:
    return await get_dataset_quality(session, ctx, dataset_id)


@router.get(
    "/{dataset_id}/preview",
    response_model=DatasetPreviewResponse,
    summary="Get sample records for preview",
)
async def get_dataset_preview_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
    ctx: WorkspaceDep,
    storage: ObjectStorageDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DatasetPreviewResponse:
    return await get_dataset_preview(session, ctx, dataset_id, limit=limit, storage=storage)


@router.get(
    "/{dataset_id}/intelligence",
    response_model=IntelligenceResponse,
    summary="Evidence-backed findings and recommendations for a dataset (M4.1)",
)
async def get_dataset_intelligence_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
    ctx: WorkspaceDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    objective: Annotated[Objective | None, Query()] = None,
    target_column: Annotated[str | None, Query(max_length=128)] = None,
) -> IntelligenceResponse:
    return await pipeline_service.dataset_intelligence(
        session, storage, settings, ctx, dataset_id, objective, target_column
    )
