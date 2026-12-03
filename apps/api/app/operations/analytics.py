"""Execution monitoring and operational analytics (docs/operations.md §Metrics).

Every number comes from persisted measurements; anything not measured is returned as ``None``
(shown as "not measured"), never as zero. Definitions:

* runs are counted by ``created_at`` inside the selected range;
* **success rate** = (succeeded + succeeded_with_warnings) / (succeeded + succeeded_with_warnings
  + failed + timed_out). Cancelled runs (a person's decision) and active runs are excluded;
* **records** are summed per run: the same source records processed by three runs count three
  times (records processed, not unique source records);
* **rejection rate** = rejected / input over runs where both were measured. Filtered and
  deduplicated rows are intentional and never counted as rejections;
* **duration** = claim to finish of the final attempt. The median needs at least
  ``MIN_MEDIAN`` finished runs and P95 at least ``MIN_P95``; otherwise they are ``None``.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.execution import states
from app.execution.sandbox import Limits
from app.models.dataset import Dataset
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.operations import PipelineSchedule
from app.models.pipeline import Pipeline
from app.operations import alerts

MIN_MEDIAN = 3
MIN_P95 = 20
_SAMPLE = 10_000
SUCCESS = ("succeeded", "succeeded_with_warnings")
DENOMINATOR = (*SUCCESS, "failed", "timed_out")
SORTS = {
    "created_at": PipelineExecution.created_at,
    "finished_at": PipelineExecution.finished_at,
    "duration_ms": PipelineExecution.duration_ms,
    "input_rows": PipelineExecution.input_rows,
    "rejected_rows": PipelineExecution.rejected_rows,
    "status": PipelineExecution.status,
}


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def window(
    start: datetime | None, end: datetime | None, default_days: int = 7
) -> tuple[datetime, datetime]:
    end = _aware(end) or datetime.now(UTC)
    start = _aware(start) or end - timedelta(days=default_days)
    if start >= end:
        start = end - timedelta(hours=1)
    if end - start > timedelta(days=366):
        start = end - timedelta(days=366)
    return start, end


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def _scope(ctx: WorkspaceContext, start: datetime, end: datetime) -> list[Any]:
    return [
        PipelineExecution.workspace_id == ctx.workspace_id,
        PipelineExecution.created_at >= start,
        PipelineExecution.created_at < end,
    ]


async def overview(
    session: AsyncSession, ctx: WorkspaceContext, start: datetime, end: datetime
) -> dict[str, Any]:
    scope = _scope(ctx, start, end)
    by_status = {s: 0 for s in states.TERMINAL | states.ACTIVE}
    for status, n in (
        await session.execute(
            select(PipelineExecution.status, func.count())
            .where(*scope)
            .group_by(PipelineExecution.status)
        )
    ).all():
        by_status[status] = int(n)
    succeeded = sum(by_status[s] for s in SUCCESS)
    denominator = sum(by_status[s] for s in DENOMINATOR)
    sums = (
        await session.execute(
            select(
                func.sum(PipelineExecution.input_rows),
                func.count(PipelineExecution.input_rows),
                func.sum(PipelineExecution.output_rows),
                func.count(PipelineExecution.output_rows),
                func.sum(PipelineExecution.rejected_rows),
                func.count(PipelineExecution.rejected_rows),
            ).where(*scope)
        )
    ).one()
    paired = (
        await session.execute(
            select(
                func.sum(PipelineExecution.input_rows), func.sum(PipelineExecution.rejected_rows)
            ).where(
                *scope,
                PipelineExecution.input_rows.is_not(None),
                PipelineExecution.rejected_rows.is_not(None),
            )
        )
    ).one()
    durations = [
        float(d or 0)
        for d in await session.scalars(
            select(PipelineExecution.duration_ms)
            .where(
                *scope,
                PipelineExecution.status.in_(DENOMINATOR),
                PipelineExecution.duration_ms.is_not(None),
            )
            .order_by(PipelineExecution.created_at.desc())
            .limit(_SAMPLE)
        )
    ]
    schedule_states = {s: 0 for s in ("active", "paused", "blocked", "completed", "disabled")}
    for state, n in (
        await session.execute(
            select(PipelineSchedule.state, func.count())
            .where(
                PipelineSchedule.workspace_id == ctx.workspace_id,
                PipelineSchedule.state != "archived",
            )
            .group_by(PipelineSchedule.state)
        )
    ).all():
        schedule_states[state] = int(n)
    return {
        "range": {"start": start, "end": end},
        "total": sum(by_status.values()),
        "by_status": by_status,
        "succeeded": by_status["succeeded"],
        "succeeded_with_warnings": by_status["succeeded_with_warnings"],
        "failed": by_status["failed"],
        "cancelled": by_status["cancelled"],
        "timed_out": by_status["timed_out"],
        "queued": by_status["queued"],
        "running": sum(by_status[s] for s in ("preparing", "running", "cancelling")),
        "success_rate": (succeeded / denominator) if denominator else None,
        "success_rate_denominator": denominator,
        "input_rows": int(sums[0] or 0) if sums[1] else None,
        "input_rows_measured_runs": int(sums[1] or 0),
        "output_rows": int(sums[2] or 0) if sums[3] else None,
        "rejected_rows": int(sums[4] or 0) if sums[5] else None,
        "rejection_rate": (int(paired[1] or 0) / int(paired[0])) if paired[0] else None,
        "duration_samples": len(durations),
        "duration_median_ms": statistics.median(durations)
        if len(durations) >= MIN_MEDIAN
        else None,
        "duration_p95_ms": percentile(durations, 0.95) if len(durations) >= MIN_P95 else None,
        "schedules": schedule_states,
        "alerts": await alerts.counts(session, ctx),
    }


def _bucket(start: datetime, end: datetime) -> timedelta:
    span = end - start
    if span <= timedelta(hours=48):
        return timedelta(hours=1)
    if span <= timedelta(days=92):
        return timedelta(days=1)
    return timedelta(days=7)


async def activity(
    session: AsyncSession, ctx: WorkspaceContext, start: datetime, end: datetime
) -> dict[str, Any]:
    """Runs per time bucket by outcome (bounded to at most ~100 buckets)."""
    size = _bucket(start, end)
    rows = (
        await session.execute(
            select(PipelineExecution.created_at, PipelineExecution.status)
            .where(*_scope(ctx, start, end))
            .limit(_SAMPLE * 5)
        )
    ).all()
    buckets: dict[int, Counter[str]] = defaultdict(Counter)
    for created, status in rows:
        index = int((_aware(created) - start) / size)  # type: ignore[operator]
        group = (
            "succeeded"
            if status == "succeeded"
            else "warnings"
            if status == "succeeded_with_warnings"
            else "failed"
            if status in {"failed", "timed_out"}
            else "cancelled"
            if status == "cancelled"
            else "active"
        )
        buckets[index][group] += 1
    count = int((end - start) / size) + 1
    return {
        "bucket_seconds": int(size.total_seconds()),
        "points": [
            {
                "start": start + i * size,
                **{
                    k: buckets[i][k]
                    for k in ("succeeded", "warnings", "failed", "cancelled", "active")
                },
            }
            for i in range(min(count, 400))
        ],
        "truncated": len(rows) >= _SAMPLE * 5,
    }


async def pipeline_health(
    session: AsyncSession, ctx: WorkspaceContext, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                PipelineExecution.pipeline_id,
                Pipeline.name,
                PipelineExecution.status,
                func.count(),
                func.max(PipelineExecution.created_at),
            )
            .join(Pipeline, Pipeline.id == PipelineExecution.pipeline_id)
            .where(*_scope(ctx, start, end))
            .group_by(PipelineExecution.pipeline_id, Pipeline.name, PipelineExecution.status)
        )
    ).all()
    out: dict[UUID, dict[str, Any]] = {}
    for pid, name, status, n, last in rows:
        entry = out.setdefault(
            pid,
            {
                "pipeline_id": pid,
                "name": name,
                "runs": 0,
                "succeeded": 0,
                "failed": 0,
                "last_run_at": None,
            },
        )
        entry["runs"] += int(n)
        if status in SUCCESS:
            entry["succeeded"] += int(n)
        if status in {"failed", "timed_out"}:
            entry["failed"] += int(n)
        if entry["last_run_at"] is None or _aware(last) > entry["last_run_at"]:
            entry["last_run_at"] = _aware(last)
    for entry in out.values():
        finished = entry["succeeded"] + entry["failed"]
        entry["success_rate"] = entry["succeeded"] / finished if finished else None
        last = await session.scalar(
            select(PipelineExecution.status)
            .where(
                PipelineExecution.workspace_id == ctx.workspace_id,
                PipelineExecution.pipeline_id == entry["pipeline_id"],
            )
            .order_by(PipelineExecution.created_at.desc())
            .limit(1)
        )
        entry["last_status"] = last
    return sorted(out.values(), key=lambda e: (-e["failed"], -e["runs"]))[:12]


# ----------------------------------------------------------------------------------- history


def _history_query(ctx: WorkspaceContext, filters: dict[str, Any]) -> tuple[Select[Any], list[Any]]:
    scope: list[Any] = [PipelineExecution.workspace_id == ctx.workspace_id]
    if filters.get("statuses"):
        scope.append(PipelineExecution.status.in_(filters["statuses"]))
    for key, column in (
        ("pipeline_id", PipelineExecution.pipeline_id),
        ("dataset_id", PipelineExecution.dataset_id),
        ("schedule_id", PipelineExecution.schedule_id),
        ("trigger", PipelineExecution.trigger),
        ("version", PipelineExecution.version),
    ):
        if filters.get(key) is not None:
            scope.append(column == filters[key])
    if filters.get("start"):
        scope.append(PipelineExecution.created_at >= filters["start"])
    if filters.get("end"):
        scope.append(PipelineExecution.created_at < filters["end"])
    q = (filters.get("q") or "").strip()
    if q:
        try:
            scope.append(PipelineExecution.id == UUID(q))
        except ValueError:
            scope.append(Pipeline.name.ilike(f"%{q.replace('%', '').replace('_', '')}%"))
    stmt = (
        select(
            PipelineExecution,
            Pipeline.name,
            Dataset.name,
            PipelineApproval.binding,
            PipelineSchedule.name,
        )
        .join(Pipeline, Pipeline.id == PipelineExecution.pipeline_id)
        .outerjoin(Dataset, Dataset.id == PipelineExecution.dataset_id)
        .outerjoin(PipelineApproval, PipelineApproval.id == PipelineExecution.approval_id)
        .outerjoin(PipelineSchedule, PipelineSchedule.id == PipelineExecution.schedule_id)
    )
    return stmt, scope


def history_row(
    row: PipelineExecution,
    pipeline_name: str | None,
    dataset_name: str | None,
    binding: dict[str, Any] | None,
    schedule_name: str | None,
    occurrence_at: datetime | None = None,
) -> dict[str, Any]:
    created = _aware(row.created_at)
    started = _aware(row.started_at)
    metrics = row.metrics or {}
    timings = metrics.get("timings") or {}
    return {
        "id": row.id,
        "pipeline_id": row.pipeline_id,
        "pipeline_name": pipeline_name,
        "version": row.version,
        "dataset_id": row.dataset_id,
        # Deleted datasets keep their name in the approval's recorded binding (provenance).
        "dataset_name": dataset_name or (binding or {}).get("dataset_name"),
        "dataset_deleted": row.dataset_id is None and bool(binding),
        "trigger": row.trigger,
        "schedule_id": row.schedule_id,
        "schedule_name": schedule_name,
        "occurrence_id": row.occurrence_id,
        "scheduled_for": occurrence_at,
        "retry_of_execution_id": row.retry_of_execution_id,
        "status": row.status,
        "failure_code": row.failure_code,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "queue_ms": timings.get("queue_ms")
        if timings.get("queue_ms") is not None
        else (int((started - created).total_seconds() * 1000) if started and created else None),
        "duration_ms": row.duration_ms,
        "input_rows": row.input_rows,
        "output_rows": row.output_rows,
        "rejected_rows": row.rejected_rows,
        "failure_policy": (metrics.get("failure_policy") or {}).get("mode"),
        "attempts": row.attempts,
        "requested_by_user_id": row.requested_by_user_id,
    }


async def history(
    session: AsyncSession,
    ctx: WorkspaceContext,
    filters: dict[str, Any],
    *,
    sort: str,
    descending: bool,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    from app.models.operations import PipelineScheduleOccurrence

    stmt, scope = _history_query(ctx, filters)
    total = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .join(Pipeline, Pipeline.id == PipelineExecution.pipeline_id)
        .where(*scope)
    )
    column = SORTS.get(sort, PipelineExecution.created_at)
    ordering = column.desc().nulls_last() if descending else column.asc().nulls_last()
    rows = (
        await session.execute(
            stmt.add_columns(PipelineScheduleOccurrence.scheduled_for)
            .outerjoin(
                PipelineScheduleOccurrence,
                PipelineScheduleOccurrence.id == PipelineExecution.occurrence_id,
            )
            .where(*scope)
            .order_by(ordering, PipelineExecution.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return {
        "items": [history_row(*r) for r in rows],
        "total": int(total or 0),
        "offset": offset,
        "limit": limit,
    }


# ------------------------------------------------------------------------------ performance


async def performance(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext, start: datetime, end: datetime
) -> dict[str, Any]:
    rows = list(
        await session.scalars(
            select(PipelineExecution)
            .where(*_scope(ctx, start, end), PipelineExecution.status.in_(states.TERMINAL))
            .order_by(PipelineExecution.created_at.desc())
            .limit(500)
        )
    )
    stages: dict[str, list[float]] = defaultdict(list)
    throughput: list[float] = []
    input_bytes: list[int] = []
    output_bytes: list[int] = []
    exit_reasons: Counter[str] = Counter()
    for row in rows:
        timings = (row.metrics or {}).get("timings") or {}
        for key in ("queue_ms", "prepare_ms", "sandbox_ms", "pipeline_ms", "publish_ms"):
            if isinstance(timings.get(key), int | float):
                stages[key].append(float(timings[key]))
        if row.input_rows and row.duration_ms:
            throughput.append(row.input_rows / (row.duration_ms / 1000))
        if isinstance((row.metrics or {}).get("input_bytes"), int):
            input_bytes.append(row.metrics["input_bytes"])
        if row.output_bytes is not None:
            output_bytes.append(row.output_bytes)
        if row.status not in SUCCESS:
            exit_reasons[row.failure_code or row.status] += 1

    def summary(values: list[float]) -> dict[str, Any]:
        return {
            "samples": len(values),
            "median": statistics.median(values) if len(values) >= MIN_MEDIAN else None,
            "p95": percentile(values, 0.95) if len(values) >= MIN_P95 else None,
        }

    retried = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(*_scope(ctx, start, end), PipelineExecution.attempts > 1)
    )
    user_retries = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(*_scope(ctx, start, end), PipelineExecution.trigger == "retry")
    )
    return {
        "range": {"start": start, "end": end},
        "runs_sampled": len(rows),
        "stages": {
            k: summary(stages[k])
            for k in ("queue_ms", "prepare_ms", "sandbox_ms", "pipeline_ms", "publish_ms")
        },
        "throughput_rows_per_second": summary(throughput),
        "input_bytes": summary([float(b) for b in input_bytes]),
        "output_bytes": summary([float(b) for b in output_bytes]),
        "runs_with_infrastructure_retries": int(retried or 0),
        "user_retries": int(user_retries or 0),
        "exit_reasons": dict(exit_reasons.most_common(12)),
        "configured_limits": Limits.from_settings(settings).as_dict(),
        # The runner reports wall-clock durations and exit reasons (timeout, out-of-memory kill);
        # it does not sample CPU or memory, so utilization is reported as unavailable.
        "measured_usage": {
            "peak_memory_mb": None,
            "cpu_seconds": None,
            "available": False,
            "note": "CPU and memory utilization are not measured by the runner; only configured "
            "limits, durations and limit violations (timeout, out-of-memory) are recorded.",
        },
    }
