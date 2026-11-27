"""Dataset business logic: file streaming, schema profiling, and metadata extraction."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.knowledge.storage import spool_upload
from app.knowledge.types import StorageError
from app.models.dataset import Dataset
from app.schemas.dataset import (
    DatasetListResponse,
    DatasetPreviewResponse,
    DatasetQualityResponse,
    DatasetResponse,
    DatasetSchemaColumn,
    DatasetSchemaResponse,
)
from app.services import quotas

logger = logging.getLogger(__name__)


def _sanitize_filename(filename: str) -> str:
    """Storage-key segment derived from the client filename (display name is kept apart)."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name).lstrip("._-")[:200]
    return cleaned or "data.csv"


def _infer_column_type(dtype: Any) -> str:
    type_str = str(dtype).lower()
    if "int" in type_str:
        return "integer"
    if "float" in type_str or "double" in type_str:
        return "float"
    if "bool" in type_str:
        return "boolean"
    if "datetime" in type_str or "timestamp" in type_str:
        return "datetime"
    return "string"


def _clean_json_val(val: Any) -> Any:
    if val is None or pd.isna(val):
        return None
    if isinstance(val, np.integer | int):
        return int(val)
    if isinstance(val, np.floating | float):
        if np.isnan(val) or np.isinf(val):
            return None
        return float(val)
    if isinstance(val, np.bool_ | bool):
        return bool(val)
    if isinstance(val, pd.Timestamp):
        return val.isoformat()
    return str(val)


def _profile_dataframe_sync(
    path: Path,
) -> tuple[int, int, dict[str, Any], dict[str, Any], list[dict[str, Any]], list[str]]:
    # Read CSV with pandas, trying UTF-8 first then Latin-1. Parser messages can quote file
    # content, so they are never returned to the client.
    try:
        try:
            df = pd.read_csv(path, encoding="utf-8")
        except UnicodeDecodeError:
            df = pd.read_csv(path, encoding="latin-1")
    except Exception as exc:
        raise AppError(
            "The file could not be parsed as CSV.", code="csv_parse_error", status_code=422
        ) from exc

    row_count = len(df)
    column_count = len(df.columns)
    columns = [str(col) for col in df.columns]

    if column_count == 0:
        raise AppError("CSV file has no columns.", code="empty_csv", status_code=422)

    dup_count = int(df.duplicated().sum())

    schema_cols: list[dict[str, Any]] = []
    null_percentages: dict[str, float] = {}
    distinct_counts: dict[str, int] = {}

    for col in columns:
        series = df[col]
        inferred = _infer_column_type(series.dtype)
        null_count = int(series.isna().sum())
        null_pct = round((null_count / max(row_count, 1)) * 100, 2)
        distinct_cnt = int(series.nunique(dropna=True))
        sample_vals = [_clean_json_val(v) for v in series.dropna().head(3).tolist()]

        schema_cols.append(
            {
                "name": col,
                "inferred_type": inferred,
                "nullable": bool(null_count > 0 or row_count == 0),
                "sample_values": sample_vals,
            }
        )
        null_percentages[col] = null_pct
        distinct_counts[col] = distinct_cnt

    schema_metadata = {"columns": schema_cols}
    quality_metadata = {
        "row_count": row_count,
        "column_count": column_count,
        "duplicate_row_count": dup_count,
        "null_percentages": null_percentages,
        "distinct_counts": distinct_counts,
        "coercion_errors": {},
    }

    # Extract preview (up to 100 rows)
    preview_rows: list[dict[str, Any]] = []
    preview_df = df.head(100)
    for _, record in preview_df.iterrows():
        row_dict = {str(k): _clean_json_val(v) for k, v in record.items()}
        preview_rows.append(row_dict)

    return row_count, column_count, schema_metadata, quality_metadata, preview_rows, columns


async def _dataset_or_404(
    session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID
) -> Dataset:
    """Workspace-scoped lookup: another workspace's dataset is indistinguishable from none."""
    dataset = await session.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.workspace_id == ctx.workspace_id)
    )
    if dataset is None:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)
    return dataset


async def ingest_dataset(
    session: AsyncSession,
    ctx: WorkspaceContext,
    chunks: AsyncIterator[bytes],
    *,
    filename: str | None,
    content_type: str | None,
    dataset_name: str | None,
    settings: Settings,
    storage: ObjectStorage,
) -> DatasetResponse:
    """Stream, profile and register a CSV upload in the caller's workspace.

    Quotas are checked before any byte is stored (count, remaining storage caps the stream),
    then re-checked under the workspace lock in the transaction that inserts the row, so
    concurrent uploads cannot jointly exceed them. Any failure removes the stored object.
    """
    orig_name = filename or "data.csv"
    if not orig_name.lower().endswith(".csv"):
        raise AppError(
            "Only CSV files are supported.", code="unsupported_file_type", status_code=400
        )
    allowance = await quotas.upload_allowance(session, settings, ctx.workspace_id, "dataset")
    await session.commit()  # end the read transaction before streaming

    dataset_id = uuid4()
    storage_key = f"ws/{ctx.workspace_id}/datasets/{dataset_id}/{_sanitize_filename(orig_name)}"
    try:
        spooled = await spool_upload(chunks, storage.temp_dir, max_bytes=allowance)
    except StorageError as exc:
        raise _upload_error(exc, settings, allowance) from None

    stored = False
    try:
        profile = await asyncio.to_thread(_profile_dataframe_sync, spooled.path)
        await storage.put_file(storage_key, spooled.path, content_type="text/csv")
        stored = True
        row_count, column_count, schema_meta, quality_meta, _preview_rows, _cols = profile

        name = (
            dataset_name.strip() if dataset_name and dataset_name.strip() else Path(orig_name).stem
        )
        await quotas.admit_upload(
            session, settings, ctx.workspace_id, "dataset", spooled.size_bytes
        )
        dataset = Dataset(
            id=dataset_id,
            workspace_id=ctx.workspace_id,
            created_by_user_id=ctx.user_id,
            name=name[:255],
            original_filename=orig_name[:255],
            storage_key=storage_key,
            file_extension="csv",
            content_type=(content_type or "text/csv")[:128],
            file_size_bytes=spooled.size_bytes,
            checksum_sha256=spooled.sha256,
            row_count=row_count,
            column_count=column_count,
            schema_metadata=schema_meta,
            quality_metadata=quality_meta,
        )
        session.add(dataset)
        await session.commit()
        await session.refresh(dataset)
        return DatasetResponse.model_validate(dataset)
    except BaseException:
        await session.rollback()
        if stored:
            await asyncio.shield(_delete_quietly(storage, storage_key))
        raise
    finally:
        spooled.path.unlink(missing_ok=True)


async def _delete_quietly(storage: ObjectStorage, key: str) -> None:
    try:
        await storage.delete(key)
    except StorageError:
        logger.warning("Dataset object cleanup failed", extra={"dataset_key_kind": "dataset"})


def _upload_error(exc: StorageError, settings: Settings, allowance: int) -> AppError:
    if exc.code == "file_too_large":
        if allowance < settings.dataset_max_bytes:
            return quotas.quota_error(
                "storage_bytes",
                "This upload would exceed the workspace storage limit. Delete files to free space.",
            )
        limit_mb = settings.dataset_max_bytes // (1024 * 1024)
        return AppError(
            f"File exceeds maximum allowed size of {limit_mb}MB.",
            code="file_too_large",
            status_code=413,
        )
    if exc.code == "empty_file":
        return AppError("The uploaded file is empty.", code="empty_file", status_code=422)
    return AppError("The file could not be stored.", code="storage_io_error", status_code=500)


async def list_datasets(
    session: AsyncSession,
    ctx: WorkspaceContext,
    limit: int = 50,
    offset: int = 0,
) -> DatasetListResponse:
    count_stmt = select(func.count(Dataset.id)).where(Dataset.workspace_id == ctx.workspace_id)
    total_result = await session.execute(count_stmt)
    total = total_result.scalar_one() or 0

    stmt = (
        select(Dataset)
        .where(Dataset.workspace_id == ctx.workspace_id)
        .order_by(Dataset.created_at.desc(), Dataset.id)
        .offset(offset)
        .limit(limit)
    )
    result = await session.execute(stmt)
    datasets = result.scalars().all()

    items = [DatasetResponse.model_validate(d) for d in datasets]
    return DatasetListResponse(items=items, total=total, limit=limit, offset=offset)


async def get_dataset(
    session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID
) -> DatasetResponse:
    dataset = await _dataset_or_404(session, ctx, dataset_id)
    return DatasetResponse.model_validate(dataset)


async def get_dataset_schema(
    session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID
) -> DatasetSchemaResponse:
    dataset = await _dataset_or_404(session, ctx, dataset_id)

    raw_cols = (dataset.schema_metadata or {}).get("columns", [])
    columns = [
        DatasetSchemaColumn(
            name=col["name"],
            inferred_type=col["inferred_type"],
            nullable=col["nullable"],
            sample_values=col.get("sample_values", []),
        )
        for col in raw_cols
    ]
    return DatasetSchemaResponse(
        dataset_id=dataset_id,
        columns=columns,
        total_columns=len(columns),
    )


async def get_dataset_quality(
    session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID
) -> DatasetQualityResponse:
    dataset = await _dataset_or_404(session, ctx, dataset_id)

    qm = dataset.quality_metadata or {}
    return DatasetQualityResponse(
        dataset_id=dataset_id,
        row_count=qm.get("row_count", dataset.row_count or 0),
        column_count=qm.get("column_count", dataset.column_count or 0),
        duplicate_row_count=qm.get("duplicate_row_count", 0),
        null_percentages=qm.get("null_percentages", {}),
        distinct_counts=qm.get("distinct_counts", {}),
        coercion_errors=qm.get("coercion_errors", {}),
    )


async def get_dataset_preview(
    session: AsyncSession,
    ctx: WorkspaceContext,
    dataset_id: UUID,
    limit: int = 50,
    *,
    storage: ObjectStorage,
) -> DatasetPreviewResponse:
    dataset = await _dataset_or_404(session, ctx, dataset_id)

    # Read preview rows bounded by limit (max 100)
    limit = min(max(limit, 1), 100)

    def _read_preview(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
        try:
            df = pd.read_csv(path, nrows=limit, encoding="utf-8")
        except UnicodeDecodeError:
            df = pd.read_csv(path, nrows=limit, encoding="latin-1")
        cols = [str(c) for c in df.columns]
        rows: list[dict[str, Any]] = []
        for _, rec in df.iterrows():
            rows.append({str(k): _clean_json_val(v) for k, v in rec.items()})
        return cols, rows

    try:
        async with storage.open_local(dataset.storage_key) as path:
            cols, rows = await asyncio.to_thread(_read_preview, path)
    except StorageError as exc:
        if exc.code == "file_missing":
            raise AppError(
                "Dataset file storage missing.", code="file_not_found", status_code=404
            ) from None
        raise AppError(
            "The dataset file could not be read.", code="storage_io_error", status_code=503
        ) from None
    return DatasetPreviewResponse(
        dataset_id=dataset_id,
        columns=cols,
        rows=rows,
        total_rows=dataset.row_count or len(rows),
        preview_limit=limit,
    )
