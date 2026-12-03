"""Data intelligence service (Milestone 4.1): bounded analysis of authorised data, caching and
the planning hand-off.

Uploaded datasets are analysed record by record inside DataPilot (object storage → worker
thread, systematic sample bounded by ``INTELLIGENCE_MAX_ROWS``, time and candidate budgets);
schema-only sources only get metadata observations. Reports hold aggregates only and are cached
on the workspace-scoped dataset row keyed by analysis version, budget, file checksum and schema
fingerprint, so a stale or foreign report is never served. No transaction is held while the
analysis runs, and nothing here calls a model.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.intelligence.analysis import Budget, FullStats, Sample, analyze_records
from app.intelligence.decisions import Directives, explicit_columns
from app.intelligence.metadata import analyze_metadata
from app.intelligence.models import (
    ANALYSIS_VERSION,
    IntelligenceReport,
    Objective,
    RecommendationSet,
)
from app.intelligence.recommend import build_set, detect_objective
from app.knowledge.types import StorageError
from app.models.dataset import Dataset
from app.pipelines import clarify
from app.pipelines.validation import DatasetSnapshot

logger = logging.getLogger(__name__)

_CHUNK_ROWS = 20_000
_semaphores: dict[int, threading.BoundedSemaphore] = {}
_semaphore_lock = threading.Lock()


def budget(settings: Settings) -> Budget:
    return Budget(
        max_rows=settings.intelligence_max_rows,
        max_columns=settings.intelligence_max_columns,
        max_checks=settings.intelligence_max_checks,
        time_seconds=settings.intelligence_time_budget_seconds,
    )


def _semaphore(size: int) -> threading.BoundedSemaphore:
    with _semaphore_lock:
        return _semaphores.setdefault(size, threading.BoundedSemaphore(size))


def _cache_key(dataset: Dataset, snapshot: DatasetSnapshot, settings: Settings) -> dict[str, str]:
    return {
        "analysis_version": ANALYSIS_VERSION,
        "budget_key": budget(settings).key(),
        "dataset_checksum": dataset.checksum_sha256,
        "schema_fingerprint": snapshot.fingerprint,
    }


def _cached(dataset: Dataset, key: dict[str, str]) -> IntelligenceReport | None:
    doc = dataset.intelligence or {}
    if doc.get("key") != key or not isinstance(doc.get("report"), dict):
        return None
    try:
        return IntelligenceReport.model_validate(doc["report"])
    except ValueError:
        return None  # an older/incompatible cache entry is recomputed, never served


def _full_stats(dataset: Dataset) -> FullStats:
    quality = dataset.quality_metadata or {}
    return FullStats(
        row_count=dataset.row_count,
        duplicate_rows=quality.get("duplicate_row_count"),
        null_pct={k: float(v) for k, v in (quality.get("null_percentages") or {}).items()},
        distinct={k: int(v) for k, v in (quality.get("distinct_counts") or {}).items()},
    )


def _none_for_na(values: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    return np.array(
        [
            None if (v is None or (isinstance(v, float) and math.isnan(v))) else str(v)
            for v in values
        ],
        dtype=object,
    )


def load_sample(
    path: Path,
    columns: tuple[tuple[str, str, bool], ...],
    row_count: int | None,
    limits: Budget,
    deadline: float,
) -> Sample:
    """Systematic sample (evenly spaced rows) read in bounded chunks: memory stays at one chunk
    plus the sample. Cells keep their raw text; pandas' default NA tokens become None, matching
    M1 profiling."""
    names = [n for n, _, _ in columns]
    total = row_count or 0
    sampled = total > limits.max_rows
    for encoding in ("utf-8", "latin-1"):
        parts: dict[str, list[np.ndarray[Any, Any]]] = {n: [] for n in names}
        taken = scanned = 0
        partial = False
        try:
            reader = pd.read_csv(path, dtype=str, chunksize=_CHUNK_ROWS, encoding=encoding)
            for chunk in reader:
                index = np.arange(scanned, scanned + len(chunk))
                if sampled:  # exactly max_rows evenly spaced rows across the file
                    quota = limits.max_rows
                    chosen = (index + 1) * quota // total > index * quota // total
                else:
                    chosen = np.ones(len(chunk), dtype=bool)
                pick = np.flatnonzero(chosen)[: max(0, limits.max_rows - taken)]
                for name in names:
                    if name in chunk.columns:
                        parts[name].append(chunk[name].to_numpy(dtype=object)[pick])
                taken += len(pick)
                scanned += len(chunk)
                if taken >= limits.max_rows:
                    break
                if time.perf_counter() > deadline:
                    partial = True
                    break
        except UnicodeDecodeError:
            continue
        except (pd.errors.ParserError, ValueError) as exc:
            raise AppError(
                "The dataset file could not be read for analysis.",
                code="analysis_read_error",
                status_code=422,
            ) from exc
        values = {
            n: _none_for_na(np.concatenate(parts[n]))
            if parts[n]
            else np.array([None] * taken, dtype=object)
            for n in names
        }
        if partial:
            method, description = (
                "partial_scan",
                (
                    f"time budget reached after scanning {scanned} of {row_count} rows; "
                    f"{taken} rows analysed"
                ),
            )
        elif sampled:
            method, description = "systematic_sample", f"{taken} evenly spaced rows of {total}"
        else:
            method, description = "all_rows", f"all {taken} rows"
        return Sample(list(columns), values, taken, method, description)
    raise AppError(  # pragma: no cover - latin-1 decodes any byte sequence
        "The dataset file could not be decoded.", code="analysis_read_error", status_code=422
    )


def _analyse_sync(
    path: Path, dataset_meta: dict[str, Any], snapshot: DatasetSnapshot, limits: Budget
) -> IntelligenceReport:
    semaphore = _semaphore(dataset_meta["concurrency"])
    if not semaphore.acquire(timeout=limits.time_seconds * 3):
        raise AppError(
            "Data analysis is busy; try again shortly.", code="analysis_busy", status_code=503
        )
    try:
        started = time.perf_counter()
        deadline = started + limits.time_seconds
        sample = load_sample(path, snapshot.columns, snapshot.row_count, limits, deadline)
        remaining = max(0.5, limits.time_seconds - (time.perf_counter() - started))
        report = analyze_records(
            sample,
            dataset_meta["stats"],
            Budget(
                max_rows=limits.max_rows,
                max_columns=limits.max_columns,
                max_checks=limits.max_checks,
                time_seconds=remaining,
                max_findings=limits.max_findings,
            ),
            source_name=snapshot.name,
            schema_fingerprint=snapshot.fingerprint,
            dataset_checksum=dataset_meta["checksum"],
        )
        report.budget = {**report.budget, "time_seconds": limits.time_seconds}
        report.budget_key = limits.key()
        report.resources["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        report.resources["sample_cells"] = sample.rows * len(snapshot.columns)
        return report
    finally:
        semaphore.release()


async def dataset_report(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    dataset: Dataset,
    snapshot: DatasetSnapshot,
) -> tuple[IntelligenceReport, bool]:
    """The cached report for this dataset version, or a fresh bounded analysis. Returns
    ``(report, cached)``. The caller's transaction is committed before the analysis runs."""
    if dataset.workspace_id != ctx.workspace_id:  # pragma: no cover - callers load scoped rows
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)
    key = _cache_key(dataset, snapshot, settings)
    cached = _cached(dataset, key)
    if cached is not None:
        return cached, True
    meta = {
        "stats": _full_stats(dataset),
        "checksum": dataset.checksum_sha256,
        "concurrency": settings.intelligence_max_concurrent,
    }
    storage_key, dataset_id = dataset.storage_key, dataset.id
    await session.commit()  # never hold a transaction during analysis
    try:
        async with storage.open_local(storage_key) as path:
            report = await asyncio.to_thread(_analyse_sync, path, meta, snapshot, budget(settings))
    except StorageError as exc:
        raise AppError(
            "The dataset file could not be read for analysis.",
            code="file_not_found" if exc.code == "file_missing" else "storage_io_error",
            status_code=404 if exc.code == "file_missing" else 503,
        ) from None
    await session.execute(
        update(Dataset)
        .where(Dataset.id == dataset_id, Dataset.workspace_id == ctx.workspace_id)
        .values(intelligence={"key": key, "report": report.model_dump(mode="json")})
    )
    await session.commit()
    logger.info(
        "Dataset analysed",
        extra={
            "dataset_id": str(dataset_id),
            "rows_analyzed": report.rows_analyzed,
            "findings": len(report.findings),
            "complete": report.complete,
            "duration_ms": report.resources.get("duration_ms"),
            "candidate_checks": report.resources.get("candidate_checks"),
        },
    )
    return report, False


async def source_report(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    snapshot: DatasetSnapshot,
    profile: dict[str, Any],
    dataset: Dataset | None,
) -> tuple[IntelligenceReport, bool]:
    if snapshot.kind == "schema" or dataset is None:
        return analyze_metadata(snapshot, profile), False
    return await dataset_report(session, storage, settings, ctx, dataset, snapshot)


async def scoped_dataset(session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID) -> Dataset:
    dataset = await session.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.workspace_id == ctx.workspace_id)
    )
    if dataset is None:
        raise AppError("Dataset not found.", code="dataset_not_found", status_code=404)
    return dataset


# --------------------------------------------------------------------------------------------
# Planning hand-off
# --------------------------------------------------------------------------------------------


def explicit_directives(snapshot: DatasetSnapshot, *texts: str | None) -> Directives:
    """Explicit "remove/keep column X" instructions; later texts (a revision instruction) win
    over earlier ones (the requirement). Contradictions within one text are refused."""
    result = Directives()
    for text in texts:
        drops, keeps = explicit_columns(text, snapshot)
        both = sorted(set(drops) & set(keeps))
        if both:
            raise AppError(
                f"The instructions both remove and keep {', '.join(both)}. Say which one you want.",
                code="conflicting_instructions",
                status_code=422,
            )
        records = [
            {"source": "instruction", "decision": "accepted", "title": f"Remove {c}", "column": c}
            for c in drops
        ] + [
            {"source": "instruction", "decision": "retained", "title": f"Keep {c}", "column": c}
            for c in keeps
        ]
        result = result.merge(Directives(drops=drops, retained=keeps, records=records))
    return result


def carried_directives(planning: dict[str, Any] | None) -> Directives:
    """Decisions of the base version that later revisions must keep honouring (a rejected
    recommendation never returns as a transformation; an accepted removal stays removed)."""
    doc = (planning or {}).get("directives") or {}
    return Directives(
        drops=[str(c) for c in doc.get("drops", [])],
        retained=[str(c) for c in doc.get("retained", [])],
        rejected=[(str(op), str(col)) for op, col in doc.get("rejected", [])],
        records=[{"source": "carried", **r} for r in (planning or {}).get("decisions", [])][:50],
    )


def objective_only(requirement: str, snapshot: DatasetSnapshot, target: str | None) -> bool:
    """The requirement states a goal but no concrete operations or columns, so evidence-backed
    recommendations are asked as decisions instead of letting the model guess."""
    if clarify._CONCRETE.search(requirement):
        return False
    text = requirement.lower()
    mentioned = [
        n for n, _, _ in snapshot.columns if len(n) > 2 and n.lower() in text and n != target
    ]
    return not mentioned


async def planning_context(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    snapshot: DatasetSnapshot,
    profile: dict[str, Any],
    dataset: Dataset | None,
    requirement: str,
    objective: Objective | None,
    target: str | None,
) -> tuple[RecommendationSet | None, bool, dict[str, Any]]:
    """Recommendations for a planning run, whether to ask them, and the trace summary.

    Analysis failures never block planning: the run continues without recommendations and the
    trace says why."""
    started = time.perf_counter()
    try:
        report, cached = await source_report(
            session, storage, settings, ctx, snapshot, profile, dataset
        )
    except AppError as exc:
        logger.warning("Data intelligence unavailable for planning", extra={"code": exc.code})
        return None, False, {"available": False, "reason": exc.code}
    rset = build_set(report, requirement, objective, target)
    # Ask recommendations for an objective-only request, and whenever the request leaves the
    # improvements to the system ("improve data types where appropriate"), even if it also
    # states explicit operations or policies: those must not suppress evidence-backed findings.
    ask = (
        (objective is not None or detect_objective(requirement) is not None)
        and objective_only(requirement, snapshot, rset.target_column)
    ) or clarify.broad_improvement(requirement)
    return rset, ask, summary(rset, cached, ask, started)


def summary(
    rset: RecommendationSet, cached: bool, asked: bool, started: float | None = None
) -> dict[str, Any]:
    report = rset.report
    return {
        "available": True,
        "analysis_version": report.analysis_version,
        "source_kind": report.source_kind,
        "evidence": "records" if report.source_kind == "dataset" else "metadata_only",
        "rows_total": report.rows_total,
        "rows_analyzed": report.rows_analyzed,
        "sampled": report.sampled,
        "sampling": report.sampling,
        "complete": report.complete,
        "incomplete": report.incomplete,
        "cached": cached,
        "objective": rset.objective,
        "objective_source": rset.objective_source,
        "target_column": rset.target_column,
        "findings": len(report.findings),
        "asked": asked,
        "recommendations": [
            {
                "id": r.id,
                "title": r.title,
                "kind": r.kind,
                "supported": r.supported,
                "unsupported_reason": r.unsupported_reason,
                "requires_approval": r.requires_approval,
                "priority": r.priority,
                "basis": r.basis,
                "confidence": r.confidence,
            }
            for r in rset.recommendations
        ],
        "resources": {
            **report.resources,
            **(
                {"planning_overhead_ms": round((time.perf_counter() - started) * 1000, 3)}
                if started is not None
                else {}
            ),
        },
        "sent_to_model": "no (only your decisions, as column names and chosen actions)",
    }
