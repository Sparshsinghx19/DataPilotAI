"""Dataset business logic: file streaming, schema profiling, and metadata extraction."""

import asyncio
import hashlib
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pandas as pd
from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.dataset import Dataset
from app.schemas.dataset import (
    DatasetListResponse,
    DatasetPreviewResponse,
    DatasetQualityResponse,
    DatasetResponse,
    DatasetSchemaColumn,
    DatasetSchemaResponse,
)

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB
CHUNK_SIZE_BYTES = 64 * 1024  # 64 KB
STORAGE_BASE_DIR = Path(__file__).resolve().parents[4] / "storage"


def _sanitize_filename(filename: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)
    return cleaned or "data.csv"


def resolve_storage_path(storage_key: str) -> Path:
    target = (STORAGE_BASE_DIR / storage_key).resolve()
    if not str(target).startswith(str(STORAGE_BASE_DIR.resolve())):
        raise AppError("Invalid storage path.", code="path_traversal", status_code=400)
    return target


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
    file_bytes: bytes,
) -> tuple[int, int, dict[str, Any], dict[str, Any], list[dict[str, Any]], list[str]]:
    # Read CSV with pandas, trying UTF-8 first then Latin-1
    try:
        df = pd.read_csv(BytesIO(file_bytes), encoding="utf-8")
    except UnicodeDecodeError:
        df = pd.read_csv(BytesIO(file_bytes), encoding="latin-1")
    except Exception as exc:
        raise AppError(
            f"Failed to parse CSV file: {exc}", code="csv_parse_error", status_code=422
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


async def ingest_dataset(
    session: AsyncSession,
    file: UploadFile,
    dataset_name: str | None = None,
) -> DatasetResponse:
    orig_name = file.filename or "data.csv"
    if not orig_name.lower().endswith(".csv"):
        raise AppError(
            "Only CSV files are supported.", code="unsupported_file_type", status_code=400
        )

    dataset_id = uuid4()
    sanitized_name = _sanitize_filename(orig_name)
    storage_key = f"datasets/{dataset_id}/{sanitized_name}"
    storage_path = resolve_storage_path(storage_key)
    storage_path.parent.mkdir(parents=True, exist_ok=True)

    hasher = hashlib.sha256()
    total_bytes = 0
    buffer = bytearray()

    try:
        while chunk := await file.read(CHUNK_SIZE_BYTES):
            total_bytes += len(chunk)
            if total_bytes > MAX_FILE_SIZE_BYTES:
                limit_mb = MAX_FILE_SIZE_BYTES // (1024 * 1024)
                raise AppError(
                    f"File exceeds maximum allowed size of {limit_mb}MB.",
                    code="file_too_large",
                    status_code=413,
                )
            hasher.update(chunk)
            buffer.extend(chunk)

        if total_bytes == 0:
            raise AppError("The uploaded file is empty.", code="empty_file", status_code=422)

        # Write to disk storage
        storage_path.write_bytes(buffer)

        # Profile in threadpool
        (
            row_count,
            column_count,
            schema_meta,
            quality_meta,
            _preview_rows,
            _cols,
        ) = await asyncio.to_thread(_profile_dataframe_sync, bytes(buffer))

        name = (
            dataset_name.strip() if dataset_name and dataset_name.strip() else Path(orig_name).stem
        )
        dataset = Dataset(
            id=dataset_id,
            name=name,
            original_filename=orig_name,
            storage_key=storage_key,
            file_extension="csv",
            content_type=file.content_type or "text/csv",
            file_size_bytes=total_bytes,
            checksum_sha256=hasher.hexdigest(),
            row_count=row_count,
            column_count=column_count,
            schema_metadata=schema_meta,
            quality_metadata=quality_meta,
        )

        session.add(dataset)
        await session.commit()
        await session.refresh(dataset)
        return DatasetResponse.model_validate(dataset)

    except Exception:
        if storage_path.exists():
            storage_path.unlink(missing_ok=True)
        raise


async def list_datasets(
    session: AsyncSession,
    limit: int = 50,
    offset: int = 0,
) -> DatasetListResponse:
    count_stmt = select(func.count(Dataset.id))
    total_result = await session.execute(count_stmt)
    total = total_result.scalar_one() or 0

    stmt = select(Dataset).order_by(Dataset.created_at.desc()).offset(offset).limit(limit)
    result = await session.execute(stmt)
    datasets = result.scalars().all()

    items = [DatasetResponse.model_validate(d) for d in datasets]
    return DatasetListResponse(items=items, total=total, limit=limit, offset=offset)


async def get_dataset(session: AsyncSession, dataset_id: UUID) -> DatasetResponse:
    stmt = select(Dataset).where(Dataset.id == dataset_id)
    result = await session.execute(stmt)
    dataset = result.scalar_one_or_none()
    if not dataset:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)
    return DatasetResponse.model_validate(dataset)


async def get_dataset_schema(session: AsyncSession, dataset_id: UUID) -> DatasetSchemaResponse:
    stmt = select(Dataset).where(Dataset.id == dataset_id)
    result = await session.execute(stmt)
    dataset = result.scalar_one_or_none()
    if not dataset:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)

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


async def get_dataset_quality(session: AsyncSession, dataset_id: UUID) -> DatasetQualityResponse:
    stmt = select(Dataset).where(Dataset.id == dataset_id)
    result = await session.execute(stmt)
    dataset = result.scalar_one_or_none()
    if not dataset:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)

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
    dataset_id: UUID,
    limit: int = 50,
) -> DatasetPreviewResponse:
    stmt = select(Dataset).where(Dataset.id == dataset_id)
    result = await session.execute(stmt)
    dataset = result.scalar_one_or_none()
    if not dataset:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)

    storage_path = resolve_storage_path(dataset.storage_key)
    if not storage_path.exists():
        raise AppError("Dataset file storage missing.", code="file_not_found", status_code=404)

    # Read preview rows bounded by limit (max 100)
    limit = min(max(limit, 1), 100)

    def _read_preview() -> tuple[list[str], list[dict[str, Any]]]:
        try:
            df = pd.read_csv(storage_path, nrows=limit, encoding="utf-8")
        except UnicodeDecodeError:
            df = pd.read_csv(storage_path, nrows=limit, encoding="latin-1")
        cols = [str(c) for c in df.columns]
        rows: list[dict[str, Any]] = []
        for _, rec in df.iterrows():
            rows.append({str(k): _clean_json_val(v) for k, v in rec.items()})
        return cols, rows

    cols, rows = await asyncio.to_thread(_read_preview)
    return DatasetPreviewResponse(
        dataset_id=dataset_id,
        columns=cols,
        rows=rows,
        total_rows=dataset.row_count or len(rows),
        preview_limit=limit,
    )
