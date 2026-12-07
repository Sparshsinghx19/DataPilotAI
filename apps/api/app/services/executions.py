"""Pipeline executions: creation, status, cancellation, results (M6, docs/execution.md).

The API never runs pipeline code: it records an execution (PostgreSQL is authoritative),
dispatches its id to the queue and serves results the worker published. Every operation is
workspace-scoped; cross-workspace ids return 404. Concurrency limits are enforced under the
workspace lock in the transaction that inserts the run, so simultaneous requests cannot exceed
them; a run occupies its slot until it reaches a terminal state (cancelling included).
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.execution import queue, states
from app.execution.sandbox import Limits, create_sandbox
from app.models.dataset import Dataset
from app.models.execution import PipelineExecution
from app.services import approvals, dataset, quotas

logger = logging.getLogger(__name__)
_PREVIEW_MAX = 200
csv.field_size_limit(1024 * 1024)


def _not_found() -> AppError:
    return AppError("Execution not found.", code="not_found", status_code=404)


def event(row: PipelineExecution, name: str, detail: str = "", *, limit: int = 100) -> None:
    """Append a lifecycle event (bounded; never record values)."""
    events = list(row.events or [])
    events.append({"at": datetime.now(UTC).isoformat(), "event": name, "detail": detail[:300]})
    row.events = events[-limit:]


def output_key(workspace_id: UUID, execution_id: UUID, name: str) -> str:
    return f"ws/{workspace_id}/executions/{execution_id}/{name}"


# ------------------------------------------------------------------------------- capabilities


async def capabilities(settings: Settings) -> dict[str, Any]:
    sandbox = create_sandbox(settings)
    reason = (
        "Managed execution is not available on this deployment: it needs an isolated "
        "container runner, which this hosting does not provide. Download the package to run "
        "it on your own infrastructure."
        if sandbox is None
        else await asyncio.to_thread(sandbox.check)
    )
    isolation = sandbox.isolation if sandbox else None
    return {
        "sandbox": {
            "mode": settings.execution_sandbox,
            "isolation": isolation,
            "available": reason is None,
            "reason": reason,
            "runner_image": settings.execution_runner_image
            if settings.execution_sandbox == "docker"
            else None,
        },
        "targets": {
            "pandas": {
                "compilation": True,
                "synthetic_validation": "sandboxed runs against the independent oracle",
                "runtime_verified": True,
                "managed_execution": reason is None,
                "external_execution": True,
            },
            "sql": {
                "compilation": True,
                "synthetic_validation": "isolated PostgreSQL when VALIDATION_SQL_URL is set",
                "runtime_verified": True,
                "managed_execution": False,
                "external_execution": True,
            },
            "pyspark": {
                "compilation": True,
                "synthetic_validation": "compile-only (no Spark runtime)",
                "runtime_verified": False,
                "managed_execution": False,
                "external_execution": True,
            },
            "yaml": {
                "compilation": True,
                "synthetic_validation": "round-trip only (a definition, not executable)",
                "runtime_verified": False,
                "managed_execution": False,
                "external_execution": False,
            },
        },
        # The sandbox limits are built exactly as an approval records them (Limits), so what the
        # workspace shows before approval is what the approval binds and the worker enforces.
        "limits": {
            **Limits.from_settings(settings).as_dict(),
            "max_input_rows": settings.execution_max_input_rows,
            "max_output_bytes": settings.execution_max_output_bytes,
            "max_concurrent_per_workspace": settings.execution_max_concurrent_per_workspace,
            "approval_ttl_hours": settings.execution_approval_ttl_hours,
            "output_retention_days": settings.execution_output_retention_days,
        },
    }


# ---------------------------------------------------------------------------------- lifecycle


async def _saved_dataset(session: AsyncSession, row: PipelineExecution) -> UUID | None:
    return await session.scalar(
        select(Dataset.id).where(
            Dataset.source_execution_id == row.id, Dataset.workspace_id == row.workspace_id
        )
    )


async def body(session: AsyncSession, row: PipelineExecution) -> dict[str, Any]:
    duration = None
    if row.started_at and row.finished_at:
        duration = round((row.finished_at - row.started_at).total_seconds() * 1000, 1)
    return {
        "id": row.id,
        "pipeline_id": row.pipeline_id,
        "version": row.version,
        "approval_id": row.approval_id,
        "artifact_id": row.artifact_id,
        "dataset_id": row.dataset_id,
        "target": row.target,
        "backend": row.backend,
        "status": row.status,
        "terminal": row.status in states.TERMINAL,
        "attempts": row.attempts,
        "worker_id": row.worker_id,
        "runner_image": row.runner_image,
        "created_at": row.created_at,
        "enqueued_at": row.enqueued_at,
        "started_at": row.started_at,
        "heartbeat_at": row.heartbeat_at,
        "finished_at": row.finished_at,
        "duration_ms": duration,
        "failure_code": row.failure_code,
        "failure_reason": row.failure_reason,
        "metrics": row.metrics or {},
        "warnings": row.warnings or [],
        "has_output": bool(row.output_key) and row.outputs_purged_at is None,
        "has_rejected": bool(row.rejected_key) and row.outputs_purged_at is None,
        "output_bytes": row.output_bytes,
        "output_sha256": row.output_sha256,
        "rejected_bytes": row.rejected_bytes,
        "outputs_purged_at": row.outputs_purged_at,
        "saved_dataset_id": await _saved_dataset(session, row),
        "requested_by_user_id": row.requested_by_user_id,
        "trigger": row.trigger,
        "schedule_id": row.schedule_id,
        "occurrence_id": row.occurrence_id,
        "retry_of_execution_id": row.retry_of_execution_id,
        "next_attempt_at": row.next_attempt_at,
    }


async def _row(
    session: AsyncSession, ctx: WorkspaceContext, execution_id: UUID, *, lock: bool = False
) -> PipelineExecution:
    stmt = select(PipelineExecution).where(
        PipelineExecution.id == execution_id,
        PipelineExecution.workspace_id == ctx.workspace_id,
    )
    if lock:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    if row is None:
        raise _not_found()
    return row


async def create(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    approval_id: UUID,
    idempotency_key: str | None,
    *,
    trigger: str = "manual",
    schedule_id: UUID | None = None,
    occurrence_id: UUID | None = None,
    retry_of: UUID | None = None,
) -> tuple[dict[str, Any], bool]:
    """Record and dispatch a run of an approved configuration. Returns (body, created).

    The single entry point for every run (manual, scheduled, user retry): the approval is
    re-checked here for the requesting principal, quotas are enforced under the workspace lock,
    and the worker re-verifies everything again before execution."""
    if idempotency_key:
        existing = await session.scalar(
            select(PipelineExecution).where(
                PipelineExecution.workspace_id == ctx.workspace_id,
                PipelineExecution.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            if existing.approval_id != approval_id:
                raise AppError(
                    "This idempotency key was used for a different request.",
                    code="idempotency_conflict",
                    status_code=409,
                )
            return await body(session, existing), False
    approval = await approvals.approval_or_404(session, ctx, approval_id)
    reasons, _ = await approvals.check_approval(
        session, storage, settings, approval, user_id=ctx.user_id
    )
    if reasons:
        raise AppError(
            "This approval cannot authorize a run: " + "; ".join(reasons) + ".",
            code="approval_invalid",
            status_code=409,
        )
    sandbox = create_sandbox(settings)
    if sandbox is None or settings.execution_sandbox == "disabled":
        raise AppError(
            "Managed execution is disabled.", code="execution_unavailable", status_code=503
        )
    await quotas.lock_workspace(session, ctx.workspace_id)
    active = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(
            PipelineExecution.workspace_id == ctx.workspace_id,
            PipelineExecution.status.in_(states.ACTIVE),
        )
    )
    if int(active or 0) >= settings.execution_max_concurrent_per_workspace:
        raise quotas.quota_error(
            "concurrent_executions",
            f"This workspace already has {active} active execution(s); the limit is "
            f"{settings.execution_max_concurrent_per_workspace}. Wait for one to finish.",
        )
    waiting = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(PipelineExecution.status.in_(states.ACTIVE))
    )
    if int(waiting or 0) >= settings.execution_max_queued_global:
        raise AppError(
            "The execution queue is full; try again shortly.",
            code="execution_queue_full",
            status_code=503,
        )
    row = PipelineExecution(
        workspace_id=ctx.workspace_id,
        pipeline_id=approval.pipeline_id,
        pipeline_version_id=approval.pipeline_version_id,
        version=approval.version,
        approval_id=approval.id,
        artifact_id=approval.artifact_id,
        dataset_id=approval.dataset_id,
        target=approval.target,
        backend=settings.execution_sandbox,
        status="queued",
        idempotency_key=idempotency_key,
        attempts=0,
        dispatch_count=0,
        requested_by_user_id=ctx.user_id,
        metrics={},
        warnings=[],
        events=[],
        trigger=trigger,
        schedule_id=schedule_id,
        occurrence_id=occurrence_id,
        retry_of_execution_id=retry_of,
    )
    event(row, "queued", f"approval verified ({trigger})")
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return await create(
            session,
            storage,
            settings,
            ctx,
            approval_id,
            idempotency_key,
            trigger=trigger,
            schedule_id=schedule_id,
            occurrence_id=occurrence_id,
            retry_of=retry_of,
        )
    await session.refresh(row)
    await dispatch(session, settings, row)
    logger.info(
        "execution created",
        extra={
            "execution_id": str(row.id),
            "pipeline_id": str(row.pipeline_id),
            "workspace_id": str(row.workspace_id),
            "event_type": "execution_created",
            "trigger": trigger,
            "schedule_id": str(schedule_id) if schedule_id else None,
            "occurrence_id": str(occurrence_id) if occurrence_id else None,
        },
    )
    return await body(session, row), True


async def dispatch(session: AsyncSession, settings: Settings, row: PipelineExecution) -> bool:
    """Send the id to the queue after the row is committed. On failure the run stays queued
    and undispatched; the worker's maintenance loop dispatches it later."""
    try:
        await asyncio.to_thread(queue.enqueue, settings, row.id)
    except Exception:
        logger.warning("execution dispatch deferred", extra={"execution_id": str(row.id)})
        event(row, "dispatch_deferred", "queue unavailable; will be dispatched by the worker")
        await session.commit()
        return False
    await session.execute(
        update(PipelineExecution)
        .where(PipelineExecution.id == row.id)
        .values(
            enqueued_at=datetime.now(UTC),
            dispatch_count=PipelineExecution.dispatch_count + 1,
        )
    )
    await session.commit()
    await session.refresh(row)
    return True


async def get(session: AsyncSession, ctx: WorkspaceContext, execution_id: UUID) -> dict[str, Any]:
    return await body(session, await _row(session, ctx, execution_id))


async def history(
    session: AsyncSession,
    ctx: WorkspaceContext,
    *,
    pipeline_id: UUID | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    scope = [PipelineExecution.workspace_id == ctx.workspace_id]
    if pipeline_id is not None:
        scope.append(PipelineExecution.pipeline_id == pipeline_id)
    total = await session.scalar(select(func.count()).select_from(PipelineExecution).where(*scope))
    rows = await session.scalars(
        select(PipelineExecution)
        .where(*scope)
        .order_by(PipelineExecution.created_at.desc(), PipelineExecution.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [await body(session, r) for r in rows],
        "total": int(total or 0),
        "offset": offset,
        "limit": limit,
    }


async def cancel(
    session: AsyncSession, ctx: WorkspaceContext, execution_id: UUID
) -> dict[str, Any]:
    row = await _row(session, ctx, execution_id, lock=True)
    if row.status in states.TERMINAL:
        raise AppError(
            f"This execution already finished ({row.status}).",
            code="execution_finished",
            status_code=409,
        )
    if row.status == "queued":
        row.status = states.transition(row.status, "cancelled")
        row.finished_at = datetime.now(UTC)
        row.failure_code = "cancelled"
        row.failure_reason = "Cancelled before it started."
        row.cancelled_by_user_id = ctx.user_id
        event(row, "cancelled", "cancelled while queued")
    elif row.status != "cancelling":
        row.status = states.transition(row.status, "cancelling")
        row.cancelled_by_user_id = ctx.user_id
        event(row, "cancel_requested", "the worker stops the sandbox")
    await session.commit()
    await session.refresh(row)
    return await body(session, row)


async def logs(
    session: AsyncSession, ctx: WorkspaceContext, execution_id: UUID, offset: int, limit: int
) -> dict[str, Any]:
    row = await _row(session, ctx, execution_id)
    events = list(row.events or [])
    return {
        "items": events[offset : offset + limit],
        "total": len(events),
        "offset": offset,
        "limit": limit,
    }


# ------------------------------------------------------------------------------------ results


def _require_outputs(row: PipelineExecution, what: str) -> str:
    key = row.output_key if what == "output" else row.rejected_key
    if row.outputs_purged_at is not None:
        raise AppError(
            "The outputs of this execution were removed by the retention policy.",
            code="outputs_expired",
            status_code=410,
        )
    if row.status not in {"succeeded", "succeeded_with_warnings"} or not key:
        raise AppError(
            "This execution has no published " + ("output." if what == "output" else "rejects."),
            code="no_output",
            status_code=404,
        )
    return key


async def _read(storage: ObjectStorage, key: str, sha256: str | None) -> bytes:
    async with storage.open_local(key) as path:
        data = await asyncio.to_thread(Path(path).read_bytes)
    if sha256 and hashlib.sha256(data).hexdigest() != sha256:
        raise AppError(
            "A stored execution output failed its integrity check.",
            code="output_integrity_error",
            status_code=409,
        )
    return data


async def output_preview(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: WorkspaceContext,
    execution_id: UUID,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    row = await _row(session, ctx, execution_id)
    data = await _read(storage, _require_outputs(row, "output"), row.output_sha256)
    reader = csv.reader(io.StringIO(data.decode("utf-8")))
    columns = next(reader, [])
    rows = [r for i, r in enumerate(reader) if offset <= i < offset + min(limit, _PREVIEW_MAX)]
    return {
        "columns": columns,
        "rows": rows,
        "offset": offset,
        "limit": limit,
        "total": (row.metrics or {}).get("output_rows"),
    }


def _rejected_rows(data: bytes, step_ops: dict[str, str]) -> list[dict[str, Any]]:
    out = []
    for r in csv.DictReader(io.StringIO(data.decode("utf-8"))):
        try:
            record = json.loads(r.get("original_record") or "{}") or json.loads(
                r.get("record") or "{}"
            )
        except ValueError:
            record = {}
        step = r.get("step_id", "")
        out.append(
            {
                "input_row": int(r.get("input_row") or 0),
                "step_id": step,
                "column": r.get("affected_column") or None,
                "reason": r.get("reason", ""),
                "category": "input_parsing"
                if step == "input"
                else step_ops.get(step, "validation"),
                "record": record,
            }
        )
    return out


async def rejected_preview(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: WorkspaceContext,
    execution_id: UUID,
    *,
    offset: int,
    limit: int,
    reason: str | None,
    step: str | None,
) -> dict[str, Any]:
    row = await _row(session, ctx, execution_id)
    data = await _read(storage, _require_outputs(row, "rejected"), row.rejected_sha256)
    rows = _rejected_rows(data, (row.metrics or {}).get("step_ops", {}))
    facets: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = f"{r['step_id']}\u0000{r['reason']}"
        facet = facets.setdefault(
            key,
            {"step_id": r["step_id"], "reason": r["reason"], "category": r["category"], "count": 0},
        )
        facet["count"] += 1
    chosen = [
        r
        for r in rows
        if (reason is None or r["reason"] == reason) and (step is None or r["step_id"] == step)
    ]
    return {
        "items": chosen[offset : offset + min(limit, _PREVIEW_MAX)],
        "total": len(chosen),
        "offset": offset,
        "limit": limit,
        "reasons": sorted(facets.values(), key=lambda f: -int(f["count"])),
        "failure_policy": (row.metrics or {}).get("failure_policy"),
    }


async def download(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: WorkspaceContext,
    execution_id: UUID,
    what: str,
) -> tuple[str, bytes]:
    row = await _row(session, ctx, execution_id)
    key = _require_outputs(row, what)
    sha = row.output_sha256 if what == "output" else row.rejected_sha256
    data = await _read(storage, key, sha)
    return f"execution-{row.id}-{'output' if what == 'output' else 'rejected'}.csv", data


async def save_as_dataset(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    execution_id: UUID,
    name: str | None,
) -> tuple[dict[str, Any], bool]:
    """Register the verified output as a new workspace dataset (idempotent per execution)."""
    row = await _row(session, ctx, execution_id)
    existing = await _saved_dataset(session, row)
    if existing is not None:
        return {"dataset_id": existing, "execution_id": row.id}, False
    data = await _read(storage, _require_outputs(row, "output"), row.output_sha256)
    await session.commit()

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(data), 1024 * 1024):
            yield data[start : start + 1024 * 1024]

    label = (name or f"pipeline-v{row.version}-output").strip()[:200]
    created = await dataset.ingest_dataset(
        session,
        ctx,
        chunks(),
        filename=f"execution-{row.id}.csv",
        content_type="text/csv",
        dataset_name=label,
        settings=settings,
        storage=storage,
    )
    try:
        await session.execute(
            update(Dataset)
            .where(Dataset.id == created.id, Dataset.workspace_id == ctx.workspace_id)
            .values(source_execution_id=row.id)
        )
        await session.commit()
    except IntegrityError:
        # A concurrent save won: keep that one, remove this duplicate.
        await session.rollback()
        duplicate = await session.get(Dataset, created.id)
        if duplicate is not None:
            key = duplicate.storage_key
            await session.delete(duplicate)
            await session.commit()
            await storage.delete(key)
        return {"dataset_id": await _saved_dataset(session, row), "execution_id": row.id}, False
    logger.info(
        "execution output saved as dataset",
        extra={"execution_id": str(row.id), "dataset_id": str(created.id)},
    )
    return {"dataset_id": created.id, "execution_id": row.id}, True
