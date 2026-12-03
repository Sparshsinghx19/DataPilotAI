"""Execution worker (M6, docs/execution.md). Run: ``uv run python -m app.execution.worker``.

The worker is trusted infrastructure: it can start runner containers, so it must not be exposed
to users and is the only process given Docker access. It never accepts code, paths or options
from a request: a queue message is an execution id, everything else is re-read from PostgreSQL
and re-verified.

Per job (``process``):
1. claim with a conditional ``queued -> preparing`` update (duplicate deliveries are no-ops);
2. re-check the approval and every binding *deep* (package hash + structure + recompilation,
   input checksum, membership, report currency) immediately before running;
3. run the verified files on the input bytes in the sandbox, with a heartbeat task that also
   observes cancellation;
4. check the output contract (header, row counts, sizes, quota) before publishing; publish the
   objects, then commit success with a status guard; a run cancelled meanwhile never publishes
   (objects are removed).

Transient infrastructure errors (Docker/Redis/storage unavailable) re-queue the run while
attempts remain; deterministic failures (verification, pipeline failure, timeout, OOM) do not.
A maintenance loop recovers runs whose heartbeat went stale, dispatches undispatched runs,
removes orphaned sandbox containers (by label only) and applies output retention.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import hashlib
import io
import logging
import os
import random
import socket
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.compiler.analysis import analyze
from app.core.config import Settings, get_settings
from app.db.object_storage import ObjectStorage, create_object_storage
from app.execution import queue, states
from app.execution.sandbox import (
    DockerSandbox,
    Limits,
    Sandbox,
    SandboxRun,
    SandboxUnavailable,
    create_sandbox,
)
from app.models.execution import PipelineApproval, PipelineExecution
from app.operations import heartbeat
from app.pipelines.spec import CastTypesStep, PipelineSpec, RenameColumnsStep
from app.services import approvals, quotas
from app.services.executions import event, output_key

logger = logging.getLogger(__name__)
WORKER_ID = f"{socket.gethostname()[:60]}-{os.getpid()}"
TRANSIENT_EXIT_CODES = {125, 126, 127}


class Transient(RuntimeError):
    """Infrastructure failure worth another attempt."""


@dataclass
class Context:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    storage: ObjectStorage
    sandbox: Sandbox | None
    worker_id: str = WORKER_ID


# ----------------------------------------------------------------------------- state updates


async def _guarded(
    session: AsyncSession, execution_id: UUID, allowed: set[str] | frozenset[str], **values: Any
) -> bool:
    """Apply ``values`` only while the row is in an allowed state (terminal states are final:
    late or duplicate messages cannot overwrite them)."""
    result = await session.execute(
        update(PipelineExecution)
        .where(PipelineExecution.id == execution_id, PipelineExecution.status.in_(allowed))
        .values(**values)
        .returning(PipelineExecution.id)
    )
    return result.scalar_one_or_none() is not None


async def _note(ctx: Context, execution_id: UUID, name: str, detail: str = "") -> None:
    async with ctx.sessions() as session:
        row = await session.get(PipelineExecution, execution_id)
        if row is not None:
            event(row, name, detail, limit=ctx.settings.execution_max_events)
            await session.commit()


async def _finish(
    ctx: Context,
    execution_id: UUID,
    status: str,
    *,
    code: str | None = None,
    reason: str | None = None,
    metrics: dict[str, Any] | None = None,
    warnings: list[dict[str, Any]] | None = None,
    allowed: frozenset[str] = states.CLAIMED,
) -> str:
    """Move a claimed run to a terminal state; returns the state actually recorded."""
    async with ctx.sessions() as session:
        row = await session.scalar(
            select(PipelineExecution).where(PipelineExecution.id == execution_id).with_for_update()
        )
        if row is None or row.status not in allowed:
            return row.status if row else "missing"
        if row.status == "cancelling" and status in {"succeeded", "succeeded_with_warnings"}:
            status, code, reason = "cancelled", "cancelled", "Cancelled during execution."
        if row.status == "cancelling" and status == "failed" and code == "cancelled":
            status = "cancelled"
        row.status = status
        row.finished_at = datetime.now(UTC)
        row.failure_code = code
        row.failure_reason = (reason or "")[:2000] or None
        if metrics is not None:
            row.metrics = metrics
        if warnings is not None:
            row.warnings = warnings
        _record_measurements(row)
        event(row, status, code or "", limit=ctx.settings.execution_max_events)
        await session.commit()
        logger.info(
            "execution finished",
            extra={
                "execution_id": str(execution_id),
                "workspace_id": str(row.workspace_id),
                "pipeline_id": str(row.pipeline_id),
                "event_type": "execution_finished",
                "status": status,
                "error_category": code,
                "attempt": row.attempts,
                "duration_ms": row.duration_ms,
            },
        )
        return status


def _record_measurements(row: PipelineExecution) -> None:
    """Copy measured values into the queryable columns (NULL = not measured, never zero)."""
    metrics = row.metrics or {}
    failure = metrics.get("failure") or {}

    def count(*values: Any) -> int | None:
        for value in values:
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        return None

    row.input_rows = count(metrics.get("input_rows"), failure.get("rows_read"))
    row.output_rows = count(metrics.get("output_rows"))
    row.rejected_rows = count(metrics.get("rejected_rows"), failure.get("rows_rejected"))
    if row.started_at is not None and row.finished_at is not None:
        started = row.started_at if row.started_at.tzinfo else row.started_at.replace(tzinfo=UTC)
        finished = (
            row.finished_at if row.finished_at.tzinfo else row.finished_at.replace(tzinfo=UTC)
        )
        row.duration_ms = max(0, int((finished - started).total_seconds() * 1000))


def retry_delay(settings: Settings, attempt: int) -> float:
    """Exponential backoff with up to 25% jitter for transient-failure retries."""
    base = settings.execution_retry_base_seconds * (2 ** max(0, attempt - 1))
    delay = min(float(base), float(settings.execution_retry_max_delay_seconds))
    return delay + random.uniform(0, delay * 0.25)  # noqa: S311 - jitter, not security


async def _requeue_or_fail(ctx: Context, execution_id: UUID, why: str) -> str:
    async with ctx.sessions() as session:
        row = await session.scalar(
            select(PipelineExecution).where(PipelineExecution.id == execution_id).with_for_update()
        )
        if row is None or row.status not in states.CLAIMED:
            return row.status if row else "missing"
        if row.status == "cancelling":
            row.status = "cancelled"
            row.finished_at = datetime.now(UTC)
            row.failure_code = "cancelled"
            event(row, "cancelled", "cancelled while infrastructure was unavailable")
        elif row.attempts < ctx.settings.execution_max_attempts:
            delay = retry_delay(ctx.settings, row.attempts)
            row.status = "queued"
            row.enqueued_at = None  # the maintenance loop re-dispatches it after the backoff
            row.worker_id = None
            row.next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
            event(
                row,
                "retry_scheduled",
                f"{why[:160]}; attempt {row.attempts + 1} in {int(delay)}s",
                limit=ctx.settings.execution_max_events,
            )
        else:
            row.status = "failed"
            row.finished_at = datetime.now(UTC)
            row.failure_code = "infrastructure_unavailable"
            row.failure_reason = f"Execution infrastructure was unavailable: {why}"[:2000]
            _record_measurements(row)
            event(row, "failed", "infrastructure_unavailable")
        await session.commit()
        return row.status


# ---------------------------------------------------------------------------------- processing


def _limits(approved: dict[str, Any], settings: Settings) -> Limits:
    """The approved limits, never above the current configuration."""
    current = Limits.from_settings(settings)
    return Limits(**{k: min(approved.get(k, v), v) for k, v in current.as_dict().items()})


async def process(ctx: Context, execution_id: UUID) -> str:
    """Run one execution. Returns the resulting state."""
    now = datetime.now(UTC)
    async with ctx.sessions() as session:
        # Conditional claim: only a queued run whose retry backoff (if any) has elapsed.
        result = await session.execute(
            update(PipelineExecution)
            .where(
                PipelineExecution.id == execution_id,
                PipelineExecution.status == "queued",
                or_(
                    PipelineExecution.next_attempt_at.is_(None),
                    PipelineExecution.next_attempt_at <= now,
                ),
            )
            .values(
                status="preparing",
                attempts=PipelineExecution.attempts + 1,
                worker_id=ctx.worker_id,
                started_at=now,
                heartbeat_at=now,
                next_attempt_at=None,
            )
            .returning(PipelineExecution.id)
        )
        claimed = result.scalar_one_or_none() is not None
        await session.commit()
    if not claimed:
        logger.info(
            "execution not claimable (duplicate delivery or not queued)",
            extra={"execution_id": str(execution_id)},
        )
        async with ctx.sessions() as session:
            row = await session.get(PipelineExecution, execution_id)
            return row.status if row else "missing"
    await _note(ctx, execution_id, "preparing", f"claimed by {ctx.worker_id}")
    try:
        return await _prepare_and_run(ctx, execution_id)
    except Transient as exc:
        return await _requeue_or_fail(ctx, execution_id, str(exc))
    except Exception:
        logger.exception("execution crashed", extra={"execution_id": str(execution_id)})
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="internal_error",
            reason="The execution failed because of an internal error.",
        )


async def _prepare_and_run(ctx: Context, execution_id: UUID) -> str:
    settings = ctx.settings
    prepare_started = time.monotonic()
    timings: dict[str, int] = {}
    async with ctx.sessions() as session:
        row = await session.get(PipelineExecution, execution_id)
        assert row is not None  # noqa: S101 - just claimed
        if row.started_at is not None and row.created_at is not None:
            created = (
                row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
            )
            started = (
                row.started_at if row.started_at.tzinfo else row.started_at.replace(tzinfo=UTC)
            )
            timings["queue_ms"] = max(0, int((started - created).total_seconds() * 1000))
        approval = await session.get(PipelineApproval, row.approval_id)
        if approval is None:
            return await _finish(
                ctx,
                execution_id,
                "failed",
                code="approval_invalid",
                reason="The approval no longer exists.",
            )
        try:
            reasons, verified = await approvals.check_approval(
                session,
                ctx.storage,
                settings,
                approval,
                user_id=row.requested_by_user_id,
                deep=True,
            )
        except (OSError, ConnectionError) as exc:
            raise Transient(f"storage unavailable ({type(exc).__name__})") from exc
        if reasons or verified is None:
            return await _finish(
                ctx,
                execution_id,
                "failed",
                code="approval_invalid",
                reason="Re-verification before execution failed: " + "; ".join(reasons),
            )
        limits = _limits(approval.limits, settings)
        failure_policy = dict(approval.failure_policy)
        storage_key = verified.dataset.storage_key
        input_bytes_expected = verified.dataset.file_size_bytes
        checksum = approval.dataset_checksum
        workspace_id = row.workspace_id
    if ctx.sandbox is None:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="execution_unavailable",
            reason="Managed execution is disabled.",
        )
    reason = await asyncio.to_thread(ctx.sandbox.check)
    if reason:
        raise Transient(reason)
    if input_bytes_expected > limits.max_input_bytes:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="input_too_large",
            reason="The input exceeds the execution input limit.",
        )
    try:
        async with ctx.storage.open_local(storage_key) as path:
            data = await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        raise Transient(f"input unavailable ({type(exc).__name__})") from exc
    if hashlib.sha256(data).hexdigest() != checksum:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="input_integrity_error",
            reason="The input file does not match the approved checksum.",
        )

    async with ctx.sessions() as session:
        moved = await _guarded(
            session, execution_id, {"preparing"}, status="running", heartbeat_at=datetime.now(UTC)
        )
        await session.commit()
    if not moved:  # cancelled while preparing
        return await _finish(
            ctx,
            execution_id,
            "cancelled",
            code="cancelled",
            reason="Cancelled before the sandbox started.",
            allowed=frozenset({"cancelling"}),
        )
    timings["prepare_ms"] = int((time.monotonic() - prepare_started) * 1000)
    image = getattr(ctx.sandbox, "image", None)
    async with ctx.sessions() as session:
        await session.execute(
            update(PipelineExecution)
            .where(PipelineExecution.id == execution_id)
            .values(runner_image=image)
        )
        row = await session.get(PipelineExecution, execution_id)
        if row is not None:
            event(row, "running", f"sandbox {ctx.sandbox.name} ({ctx.sandbox.isolation})")
        await session.commit()

    cancel = threading.Event()
    stop = asyncio.Event()
    beat = asyncio.create_task(_heartbeat(ctx, execution_id, cancel, stop))
    try:
        run = await asyncio.to_thread(
            ctx.sandbox.run,
            verified.files,
            {"main": data},
            limits=limits,
            label=f"x-{execution_id.hex}",
            kind="execution",
            cancelled=cancel.is_set,
        )
    except SandboxUnavailable as exc:
        raise Transient(str(exc)) from exc
    finally:
        stop.set()
        await beat
    return await _conclude(
        ctx, execution_id, workspace_id, verified.spec, run, data, failure_policy, limits, timings
    )


async def _heartbeat(
    ctx: Context, execution_id: UUID, cancel: threading.Event, stop: asyncio.Event
) -> None:
    while not stop.is_set():
        try:
            async with ctx.sessions() as session:
                result = await session.execute(
                    update(PipelineExecution)
                    .where(
                        PipelineExecution.id == execution_id,
                        PipelineExecution.status.in_(states.CLAIMED),
                    )
                    .values(heartbeat_at=datetime.now(UTC))
                    .returning(PipelineExecution.status)
                )
                status = result.scalar_one_or_none()
                await session.commit()
            if status in (None, "cancelling"):
                cancel.set()
        except Exception:
            logger.warning("heartbeat failed", extra={"execution_id": str(execution_id)})
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=ctx.settings.execution_heartbeat_seconds)


def _count_rows(data: bytes) -> tuple[list[str], int]:
    header, count, _ = _scan_output(data)
    return header, count


def _scan_output(data: bytes) -> tuple[list[str], int, dict[str, int]]:
    """Header, row count and per-column empty-cell counts (measured, no values kept)."""
    reader = csv.reader(io.StringIO(data.decode("utf-8")))
    header = next(reader, [])
    empty = [0] * len(header)
    count = 0
    for record in reader:
        count += 1
        for i, value in enumerate(record[: len(header)]):
            if value == "":
                empty[i] += 1
    return header, count, dict(zip(header, empty, strict=True))


def _plan_columns(spec: PipelineSpec) -> dict[str, Any]:
    analysis = analyze(spec, "pandas")
    inputs = [c for c, _ in analysis.input_columns]
    outputs = list(analysis.output_columns)
    renamed: dict[str, str] = {}
    retyped: dict[str, str] = {}
    for step in spec.steps:
        if isinstance(step, RenameColumnsStep):
            renamed.update(step.params.mapping)
        if isinstance(step, CastTypesStep):
            retyped.update(step.params.casts)
    return {
        "input_columns": len(inputs),
        "output_columns": len(outputs),
        "output_column_names": outputs,
        "columns_removed": [c for c in inputs if c not in outputs and c not in renamed],
        "columns_renamed": renamed,
        "columns_retyped": retyped,
        "step_ops": {s.id: s.op for s in spec.steps},
    }


def _measured(summary: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    read = int(summary.get("rows_read") or 0)
    written = int(summary.get("rows_written") or 0)
    rejected = int(summary.get("rows_rejected") or 0)
    filtered = int(summary.get("rows_filtered") or 0)
    deduped = int(summary.get("rows_deduplicated") or 0)
    return {
        "input_rows": read,
        "output_rows": written,
        "rejected_rows": rejected,
        "filtered_rows": filtered,
        "deduplicated_rows": deduped,
        "rejection_basis_points": (rejected * 10000 // read) if read else 0,
        "rows_reconciled": read == written + rejected + filtered + deduped,
        "rejections": summary.get("rejections") or {},
        **{k: plan[k] for k in plan if k != "output_column_names"},
    }


async def _conclude(
    ctx: Context,
    execution_id: UUID,
    workspace_id: UUID,
    spec: PipelineSpec,
    run: SandboxRun,
    data: bytes,
    failure_policy: dict[str, Any],
    limits: Limits,
    timings: dict[str, int] | None = None,
) -> str:
    settings = ctx.settings
    plan = _plan_columns(spec)
    stage_timings: dict[str, Any] = {**(timings or {}), "sandbox_ms": run.duration_ms}
    base: dict[str, Any] = {
        "timings": stage_timings,
        "sandbox_ms": run.duration_ms,
        "input_bytes": len(data),
        "failure_policy": failure_policy,
        "runner_image_id": run.image_id,
        "llm_calls": 0,
    }
    if run.cancelled:
        return await _finish(
            ctx,
            execution_id,
            "cancelled",
            code="cancelled",
            reason="Cancelled during execution; the sandbox was stopped.",
            metrics=base,
        )
    result = run.results.get("main")
    if run.timed_out or (result is not None and result.timed_out):
        return await _finish(
            ctx,
            execution_id,
            "timed_out",
            code="timeout",
            reason=f"The run exceeded {limits.timeout_seconds} seconds.",
            metrics=base,
        )
    if run.oom_killed or run.exit_code == 137:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="out_of_memory",
            reason=f"The run exceeded the {limits.memory_mb} MB memory limit.",
            metrics=base,
        )
    if run.exit_code in TRANSIENT_EXIT_CODES:
        raise Transient(f"sandbox exit {run.exit_code}")
    if run.exit_code != 0 or result is None:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="sandbox_error",
            reason=run.runner_error or f"The sandbox exited with {run.exit_code}.",
            metrics=base,
        )
    base["pipeline_ms"] = result.duration_ms
    stage_timings["pipeline_ms"] = result.duration_ms
    if result.exit_code == 2:
        failure = result.failure or {}
        step = str(failure.get("step") or "")
        code = {
            "quality": "failure_policy_triggered",
            "input": "input_rejected",
            "review": "review_required",
        }.get(step, "pipeline_failed")
        metrics = {
            **base,
            **plan,
            "failure": {
                "step": step,
                "rows_read": failure.get("rows_read"),
                "rows_rejected": failure.get("rows_rejected"),
                "rejections": failure.get("rejections"),
                "limit_rows": failure.get("limit_rows"),
                "threshold_percent": failure.get("threshold_percent"),
            },
        }
        metrics.pop("output_column_names", None)
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code=code,
            reason=str(failure.get("reason") or "The pipeline failed.")[:1000],
            metrics=metrics,
        )
    if result.exit_code != 0 or result.summary is None:
        diag = result.stderr_tail[-settings.execution_max_diagnostic_bytes :]
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="pipeline_crashed",
            reason="The generated pipeline exited unexpectedly.",
            metrics={**base, "diagnostics": diag},
        )
    summary = result.summary
    measured = {**base, **_measured(summary, plan)}
    if result.output_too_large:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="output_too_large",
            reason="The output exceeds the execution output limit.",
            metrics=measured,
        )
    if result.output is None:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="output_missing",
            reason="The pipeline produced no output file.",
            metrics=measured,
        )
    header, count, empty_cells = _scan_output(result.output)
    measured["output_null_counts"] = empty_cells
    problems = []
    if header != plan["output_column_names"]:
        problems.append("the output columns differ from the approved plan")
    if count != measured["output_rows"]:
        problems.append("the output row count differs from the reported count")
    if spec.quality.rejected_rows_output:
        rejected_count = _count_rows(result.rejected)[1] if result.rejected else 0
        if rejected_count != measured["rejected_rows"]:
            problems.append("the rejected-record count differs from the reported count")
    if problems:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="output_contract_violation",
            reason="; ".join(problems),
            metrics=measured,
        )
    warnings = list(summary.get("warnings") or [])
    if not measured["rows_reconciled"]:
        warnings.append(
            {
                "code": "row_counts_unreconciled",
                "message": "Input rows do not equal output + rejected + filtered + "
                "deduplicated rows.",
            }
        )
    measured["output_bytes"] = len(result.output)
    status = "succeeded_with_warnings" if warnings else "succeeded"
    return await _publish(
        ctx,
        execution_id,
        workspace_id,
        result.output,
        result.rejected if spec.quality.rejected_rows_output else None,
        status,
        measured,
        warnings,
    )


async def _publish(
    ctx: Context,
    execution_id: UUID,
    workspace_id: UUID,
    output: bytes,
    rejected: bytes | None,
    status: str,
    metrics: dict[str, Any],
    warnings: list[dict[str, Any]],
) -> str:
    settings = ctx.settings
    publish_started = time.monotonic()
    size = len(output) + len(rejected or b"")
    async with ctx.sessions() as session:
        await quotas.lock_workspace(session, workspace_id)
        _, _, stored = await quotas.measure_storage(session, workspace_id)
        await session.commit()
    if stored + size > settings.quota_max_storage_bytes:
        return await _finish(
            ctx,
            execution_id,
            "failed",
            code="storage_quota_exceeded",
            reason="Saving the results would exceed the workspace storage limit.",
            metrics=metrics,
            warnings=warnings,
        )
    keys: dict[str, tuple[str, str, int]] = {}
    try:
        for name, blob in (("output.csv", output), ("rejected.csv", rejected)):
            if blob is None:
                continue
            key = output_key(workspace_id, execution_id, name)
            temp = ctx.storage.temp_dir / f"exec-{execution_id.hex}-{name}"
            await asyncio.to_thread(temp.write_bytes, blob)
            await ctx.storage.put_file(key, temp, content_type="text/csv")
            keys[name] = (key, hashlib.sha256(blob).hexdigest(), len(blob))
    except Exception as exc:
        await _remove(ctx, keys)
        raise Transient(f"storage write failed ({type(exc).__name__})") from exc
    metrics = {
        **metrics,
        "timings": {
            **(metrics.get("timings") or {}),
            "publish_ms": int((time.monotonic() - publish_started) * 1000),
        },
    }
    values: dict[str, Any] = {
        "status": status,
        "finished_at": datetime.now(UTC),
        "metrics": metrics,
        "warnings": warnings,
        "failure_code": None,
        "failure_reason": None,
    }
    if "output.csv" in keys:
        values.update(
            output_key=keys["output.csv"][0],
            output_sha256=keys["output.csv"][1],
            output_bytes=keys["output.csv"][2],
        )
    if "rejected.csv" in keys:
        values.update(
            rejected_key=keys["rejected.csv"][0],
            rejected_sha256=keys["rejected.csv"][1],
            rejected_bytes=keys["rejected.csv"][2],
        )
    async with ctx.sessions() as session:
        published = await _guarded(session, execution_id, {"running"}, **values)
        if published:
            row = await session.get(PipelineExecution, execution_id)
            if row is not None:
                await session.refresh(row)
                _record_measurements(row)
                event(row, status, "results published", limit=settings.execution_max_events)
        await session.commit()
    if published:
        logger.info(
            "execution succeeded", extra={"execution_id": str(execution_id), "status": status}
        )
        return status
    # Cancelled (or recovered elsewhere) while publishing: never expose the results.
    await _remove(ctx, keys)
    return await _finish(
        ctx,
        execution_id,
        "cancelled",
        code="cancelled",
        reason="Cancelled during execution; results were discarded.",
        metrics=metrics,
        allowed=frozenset({"cancelling"}),
    )


async def _remove(ctx: Context, keys: dict[str, tuple[str, str, int]]) -> None:
    for key, _, _ in keys.values():
        try:
            await ctx.storage.delete(key)
        except Exception:
            logger.warning("could not remove unpublished output")


# --------------------------------------------------------------------------------- maintenance


async def maintain(ctx: Context) -> dict[str, int]:
    """Recover stale runs, dispatch undispatched ones, clean orphans, apply retention."""
    settings = ctx.settings
    now = datetime.now(UTC)
    counts = {"recovered": 0, "dispatched": 0, "orphans_removed": 0, "outputs_purged": 0}
    stale_before = now - timedelta(seconds=settings.execution_stale_after_seconds)
    async with ctx.sessions() as session:
        stale = list(
            await session.scalars(
                select(PipelineExecution.id)
                .where(
                    PipelineExecution.status.in_(states.CLAIMED),
                    or_(
                        PipelineExecution.heartbeat_at.is_(None),
                        PipelineExecution.heartbeat_at < stale_before,
                    ),
                )
                .limit(50)
            )
        )
    for execution_id in stale:
        await _requeue_or_fail(ctx, execution_id, "worker lost (stale heartbeat)")
        counts["recovered"] += 1

    redispatch_before = now - timedelta(seconds=settings.execution_requeue_after_seconds)
    async with ctx.sessions() as session:
        pending = list(
            await session.scalars(
                select(PipelineExecution)
                .where(
                    PipelineExecution.status == "queued",
                    or_(
                        PipelineExecution.enqueued_at.is_(None),
                        PipelineExecution.enqueued_at < redispatch_before,
                    ),
                    or_(
                        PipelineExecution.next_attempt_at.is_(None),
                        PipelineExecution.next_attempt_at <= now,
                    ),
                )
                .order_by(PipelineExecution.created_at)
                .limit(50)
            )
        )
        for row in pending:
            try:
                await asyncio.to_thread(queue.enqueue, settings, row.id)
            except Exception:
                logger.warning("dispatch still unavailable")
                break
            row.enqueued_at = datetime.now(UTC)
            row.dispatch_count += 1
            event(row, "dispatched", "by the maintenance loop", limit=settings.execution_max_events)
            counts["dispatched"] += 1
        await session.commit()

    if isinstance(ctx.sandbox, DockerSandbox) and ctx.sandbox.check() is None:
        fresh = now - timedelta(seconds=settings.execution_stale_after_seconds)
        async with ctx.sessions() as session:
            alive = {
                f"x-{i.hex}"
                for i in await session.scalars(
                    select(PipelineExecution.id).where(
                        PipelineExecution.status.in_(states.CLAIMED),
                        PipelineExecution.heartbeat_at >= fresh,
                    )
                )
            }
        for box in await asyncio.to_thread(ctx.sandbox.list_sandboxes):
            old_synthetic = box["kind"] == "synthetic" and any(
                unit in box["age"] for unit in ("hour", "day", "week", "month", "year")
            )
            orphan = box["kind"] == "execution" and box["job"] not in alive
            if old_synthetic or orphan:
                await asyncio.to_thread(ctx.sandbox.remove, box["name"])
                counts["orphans_removed"] += 1

    expire_before = now - timedelta(days=settings.execution_output_retention_days)
    async with ctx.sessions() as session:
        expired = list(
            await session.scalars(
                select(PipelineExecution)
                .where(
                    PipelineExecution.finished_at < expire_before,
                    PipelineExecution.outputs_purged_at.is_(None),
                    or_(
                        PipelineExecution.output_key.is_not(None),
                        PipelineExecution.rejected_key.is_not(None),
                    ),
                )
                .limit(50)
            )
        )
        for row in expired:
            for key in (row.output_key, row.rejected_key):
                if key:
                    await ctx.storage.delete(key)
            row.outputs_purged_at = datetime.now(UTC)
            row.output_bytes = row.rejected_bytes = None
            event(row, "outputs_purged", "retention policy", limit=settings.execution_max_events)
            counts["outputs_purged"] += 1
        await session.commit()
    if any(counts.values()):
        logger.info("execution maintenance", extra=counts)
    return counts


# ------------------------------------------------------------------------------------ process


_CONTEXT: Context | None = None


def _context(settings: Settings) -> tuple[Context, Any]:
    from app.db.postgres import create_db_engine, create_session_factory

    engine = create_db_engine(settings)
    return (
        Context(
            settings=settings,
            sessions=create_session_factory(engine),
            storage=create_object_storage(settings),
            sandbox=create_sandbox(settings),
        ),
        engine,
    )


def run_execution_job(execution_id: str) -> str:
    """RQ entry point. The message is only an id; everything else comes from PostgreSQL."""
    settings = get_settings()

    async def main() -> str:
        ctx, engine = _context(settings)
        try:
            return await process(ctx, UUID(execution_id))
        finally:
            await engine.dispose()

    return asyncio.run(main())


def _maintenance_loop(settings: Settings, stop: threading.Event, interval: float) -> None:
    async def once() -> None:
        ctx, engine = _context(settings)
        try:
            ready = ctx.sandbox is not None and ctx.sandbox.check() is None
            async with ctx.sessions() as session:
                await heartbeat.beat(
                    session,
                    heartbeat.instance_id("worker", WORKER_ID),
                    "worker",
                    {"sandbox": settings.execution_sandbox, "sandbox_ready": ready},
                )
            await maintain(ctx)
        finally:
            await engine.dispose()

    while not stop.is_set():
        try:
            asyncio.run(once())
        except Exception:
            logger.exception("execution maintenance failed")
        stop.wait(interval)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - process entry point
    from rq import SimpleWorker
    from rq.timeouts import TimerDeathPenalty

    from app.core.logging import configure_logging

    parser = argparse.ArgumentParser(description="DataPilot execution worker")
    parser.add_argument("--burst", action="store_true", help="exit when the queue is empty")
    parser.add_argument("--maintenance-interval", type=float, default=30.0)
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings)
    sandbox = create_sandbox(settings)
    reason = sandbox.check() if sandbox else "execution disabled"
    logger.info(
        "execution worker starting",
        extra={
            "worker_id": WORKER_ID,
            "sandbox": settings.execution_sandbox,
            "sandbox_ready": reason is None,
        },
    )
    if reason:
        logger.warning(
            "sandbox unavailable at startup; runs are re-queued until it is",
            extra={"reason": reason},
        )
    stop = threading.Event()
    thread = threading.Thread(
        target=_maintenance_loop, args=(settings, stop, args.maintenance_interval), daemon=True
    )
    thread.start()

    class ExecutionWorker(SimpleWorker):
        # Works on Windows (no fork, no SIGALRM); one job at a time per process.
        death_penalty_class = TimerDeathPenalty

    connection = queue.redis_connection(settings)
    worker = ExecutionWorker(
        [queue.queue(settings, connection)],
        connection=connection,
        name=f"datapilot-{WORKER_ID}-{int(time.time())}",
    )
    try:
        worker.work(burst=args.burst, with_scheduler=False)
    finally:
        stop.set()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
