"""Dataset endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, UploadFile, status

from app.api.deps import DbSessionDep
from app.schemas.dataset import (
    DatasetListResponse,
    DatasetPreviewResponse,
    DatasetQualityResponse,
    DatasetResponse,
    DatasetSchemaResponse,
)
from app.services.dataset import (
    get_dataset,
    get_dataset_preview,
    get_dataset_quality,
    get_dataset_schema,
    ingest_dataset,
    list_datasets,
)

router = APIRouter(prefix="/datasets", tags=["datasets"])


@router.post(
    "",
    response_model=DatasetResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and register a new CSV dataset",
)
async def upload_dataset_endpoint(
    session: DbSessionDep,
    file: Annotated[UploadFile, File(description="CSV file to upload")],
    name: Annotated[str | None, Form(description="Optional custom dataset name")] = None,
) -> DatasetResponse:
    return await ingest_dataset(session, file, dataset_name=name)


@router.get(
    "",
    response_model=DatasetListResponse,
    summary="List registered datasets",
)
async def list_datasets_endpoint(
    session: DbSessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DatasetListResponse:
    return await list_datasets(session, limit=limit, offset=offset)


@router.get(
    "/{dataset_id}",
    response_model=DatasetResponse,
    summary="Get dataset metadata by ID",
)
async def get_dataset_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
) -> DatasetResponse:
    return await get_dataset(session, dataset_id)


@router.get(
    "/{dataset_id}/schema",
    response_model=DatasetSchemaResponse,
    summary="Get dataset column schema and inferred types",
)
async def get_dataset_schema_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
) -> DatasetSchemaResponse:
    return await get_dataset_schema(session, dataset_id)


@router.get(
    "/{dataset_id}/quality",
    response_model=DatasetQualityResponse,
    summary="Get dataset data quality summary",
)
async def get_dataset_quality_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
) -> DatasetQualityResponse:
    return await get_dataset_quality(session, dataset_id)


@router.get(
    "/{dataset_id}/preview",
    response_model=DatasetPreviewResponse,
    summary="Get sample records for preview",
)
async def get_dataset_preview_endpoint(
    dataset_id: UUID,
    session: DbSessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DatasetPreviewResponse:
    return await get_dataset_preview(session, dataset_id, limit=limit)
