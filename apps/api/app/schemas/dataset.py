"""Dataset schemas for API request and response contracts."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DatasetResponse(BaseModel):
    """Public representation of a registered dataset. Storage keys are never exposed."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    original_filename: str
    file_extension: str
    content_type: str
    file_size_bytes: int
    checksum_sha256: str
    row_count: int | None = None
    column_count: int | None = None
    # M6 provenance: the execution this dataset was saved from (None for uploads).
    source_execution_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class DatasetListResponse(BaseModel):
    """Paginated list of datasets."""

    items: list[DatasetResponse]
    total: int
    limit: int
    offset: int


class DatasetSchemaColumn(BaseModel):
    name: str
    inferred_type: str = Field(
        description="Inferred data type: string, integer, float, boolean, datetime"
    )
    nullable: bool
    sample_values: list[Any] = Field(default_factory=list)


class DatasetSchemaResponse(BaseModel):
    dataset_id: UUID
    columns: list[DatasetSchemaColumn]
    total_columns: int


class DatasetQualityResponse(BaseModel):
    dataset_id: UUID
    row_count: int
    column_count: int
    duplicate_row_count: int
    null_percentages: dict[str, float]
    distinct_counts: dict[str, int]
    coercion_errors: dict[str, int] = Field(default_factory=dict)


class DatasetPreviewResponse(BaseModel):
    dataset_id: UUID
    columns: list[str]
    rows: list[dict[str, Any]]
    total_rows: int
    preview_limit: int
