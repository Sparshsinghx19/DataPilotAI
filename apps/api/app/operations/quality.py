"""Data quality history and schema drift (docs/operations.md §Quality).

Measured quality comes from what runs recorded (row counts, rejections by step and reason, output
empty-cell counts) and from dataset profiles; it is never mixed with predicted impact (M5).
Definitions:

* rejection rate = rejected / input rows of one run; filtered and deduplicated rows are
  intentional and never counted as rejections; one rejected row may have failed several checks,
  so rejected rows are not a count of violations;
* a *series* is one pipeline version on one input checksum (fixed-snapshot runs) — points from
  different versions or inputs are labelled, never silently merged into one trend.

Schema comparison never infers renames from similar names and never coerces types: it reports
added, missing and retyped columns, order and measured nullability, and classifies each change as
breaking or not against the runtime contract (the runtime reads exactly the declared columns, in
order, by header).
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.execution import states
from app.models.dataset import Dataset
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.operations import PipelineSchedule
from app.models.pipeline import Pipeline
from app.services import approvals, pipelines

_POINTS = 200


async def trend(
    session: AsyncSession,
    ctx: WorkspaceContext,
    *,
    pipeline_id: UUID | None,
    dataset_id: UUID | None,
    version: int | None,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    scope = [
        PipelineExecution.workspace_id == ctx.workspace_id,
        PipelineExecution.status.in_(states.TERMINAL),
        PipelineExecution.finished_at >= start,
        PipelineExecution.finished_at < end,
    ]
    if pipeline_id:
        scope.append(PipelineExecution.pipeline_id == pipeline_id)
    if dataset_id:
        scope.append(PipelineExecution.dataset_id == dataset_id)
    if version:
        scope.append(PipelineExecution.version == version)
    rows = list(
        (
            await session.execute(
                select(PipelineExecution, Pipeline.name, PipelineApproval.dataset_checksum)
                .join(Pipeline, Pipeline.id == PipelineExecution.pipeline_id)
                .outerjoin(PipelineApproval, PipelineApproval.id == PipelineExecution.approval_id)
                .where(*scope)
                .order_by(PipelineExecution.finished_at.desc())
                .limit(_POINTS)
            )
        ).all()
    )
    rows.reverse()
    points: list[dict[str, Any]] = []
    reasons: Counter[tuple[str, str]] = Counter()
    events: list[dict[str, Any]] = []
    series: set[str] = set()
    for row, name, checksum in rows:
        m = row.metrics or {}
        key = f"{row.pipeline_version_id}:{checksum or 'unknown'}"
        series.add(key)
        rate = (
            row.rejected_rows / row.input_rows
            if row.input_rows and row.rejected_rows is not None
            else None
        )
        points.append(
            {
                "execution_id": row.id,
                "at": row.finished_at,
                "status": row.status,
                "pipeline_id": row.pipeline_id,
                "pipeline_name": name,
                "version": row.version,
                "series": key,
                "input_rows": row.input_rows,
                "output_rows": row.output_rows,
                "rejected_rows": row.rejected_rows,
                "filtered_rows": m.get("filtered_rows"),
                "deduplicated_rows": m.get("deduplicated_rows"),
                "rejection_rate": rate,
                "failure_policy": (m.get("failure_policy") or {}).get("mode"),
                "warnings": len(row.warnings or []),
            }
        )
        rejections = m.get("rejections") or (m.get("failure") or {}).get("rejections") or {}
        if isinstance(rejections, dict):
            for step, by_reason in rejections.items():
                if isinstance(by_reason, dict):
                    for reason, n in by_reason.items():
                        if isinstance(n, int):
                            reasons[(str(step), str(reason))] += n
        if row.input_rows == 0:
            events.append(
                {
                    "execution_id": row.id,
                    "at": row.finished_at,
                    "kind": "empty_input",
                    "message": "The input had no data rows.",
                }
            )
        if row.input_rows and row.rejected_rows == row.input_rows:
            events.append(
                {
                    "execution_id": row.id,
                    "at": row.finished_at,
                    "kind": "all_rejected",
                    "message": "Every input row was rejected.",
                }
            )
        if row.status == "succeeded" and row.output_rows == 0:
            events.append(
                {
                    "execution_id": row.id,
                    "at": row.finished_at,
                    "kind": "empty_output",
                    "message": "The run produced no output rows.",
                }
            )
        for w in row.warnings or []:
            events.append(
                {
                    "execution_id": row.id,
                    "at": row.finished_at,
                    "kind": "warning",
                    "message": str(w.get("message") or w.get("code"))[:300],
                }
            )
        if row.failure_code == "failure_policy_triggered":
            events.append(
                {
                    "execution_id": row.id,
                    "at": row.finished_at,
                    "kind": "failure_policy",
                    "message": (row.failure_reason or "")[:300],
                }
            )
    return {
        "range": {"start": start, "end": end},
        "points": points,
        "series_count": len(series),
        "mixed_series": len(series) > 1,
        "top_rejection_reasons": [
            {"step_id": step, "reason": reason, "count": n}
            for (step, reason), n in reasons.most_common(10)
        ],
        "events": events[-50:][::-1],
    }


# --------------------------------------------------------------------------------- schemas


def _dataset_schema(d: Dataset) -> list[dict[str, Any]]:
    try:
        snapshot, _ = pipelines.dataset_snapshot(d)
    except AppError:
        return []
    return [{"name": n, "type": t, "nullable": nl} for n, t, nl in snapshot.columns]


def compare_schemas(base: list[dict[str, Any]], current: list[dict[str, Any]]) -> dict[str, Any]:
    """Differences of ``current`` against ``base`` (both [{name, type, nullable}])."""
    b = {c["name"]: c for c in base}
    c_ = {c["name"]: c for c in current}
    added = [n for n in c_ if n not in b]
    missing = [n for n in b if n not in c_]
    changes: list[dict[str, Any]] = []
    for name in b:
        if name not in c_:
            continue
        if b[name]["type"] != c_[name]["type"]:
            changes.append(
                {"column": name, "kind": "type", "from": b[name]["type"], "to": c_[name]["type"]}
            )
        if b[name].get("nullable") is False and c_[name].get("nullable") is True:
            changes.append(
                {
                    "column": name,
                    "kind": "nullability",
                    "from": "no missing values",
                    "to": "has missing values",
                }
            )
    shared = [n for n in b if n in c_]
    order_changed = shared != [n for n in c_ if n in b]
    return {
        "added": added,
        "missing": missing,
        "changes": changes,
        "order_changed": order_changed,
        "identical": not (added or missing or changes or order_changed),
        "renames_inferred": False,
    }


async def _dataset(session: AsyncSession, ctx: WorkspaceContext, dataset_id: UUID) -> Dataset:
    d = await session.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.workspace_id == ctx.workspace_id)
    )
    if d is None:
        raise AppError("Dataset not found.", code="not_found", status_code=404)
    return d


async def schema_compare(
    session: AsyncSession,
    settings: Settings,
    ctx: WorkspaceContext,
    *,
    dataset_id: UUID,
    against_dataset_id: UUID | None,
    pipeline_id: UUID | None,
    version: int | None,
) -> dict[str, Any]:
    current = await _dataset(session, ctx, dataset_id)
    result: dict[str, Any] = {"dataset_id": current.id, "dataset_name": current.name}
    if against_dataset_id is not None:
        base = await _dataset(session, ctx, against_dataset_id)
        diff = compare_schemas(_dataset_schema(base), _dataset_schema(current))
        result["against_dataset"] = {"id": base.id, "name": base.name, **diff}
    if pipeline_id is not None and version is not None:
        compilable = await pipelines.spec_for_compilation(session, ctx, pipeline_id, version)
        binding = approvals.evaluate_binding(compilable.spec, current, settings)
        breaking = [f for f in binding["findings"] if f["severity"] == "blocking"]
        result["against_plan"] = {
            "pipeline_id": pipeline_id,
            "version": version,
            **compare_schemas(binding["expected"], binding["actual"]),
            "types": binding["types"],
            "findings": binding["findings"],
            "compatible": binding["compatible"],
            "breaking": [f["code"] for f in breaking],
            "note": "Runs need a binding with no blocking findings and a new approval for this "
            "exact input; columns are never renamed, dropped or coerced automatically.",
        }
    if "against_dataset" not in result and "against_plan" not in result:
        raise AppError(
            "Choose a dataset or a pipeline version to compare against.",
            code="invalid_request",
            status_code=422,
        )
    return result


async def recent_schema_changes(
    session: AsyncSession, ctx: WorkspaceContext, *, pipeline_id: UUID | None, limit: int = 10
) -> dict[str, Any]:
    """Input schema changes between consecutive runs of the same pipeline, from the schemas the
    approvals recorded (kept even when a dataset is later deleted). ``comparisons`` counts the
    consecutive pairs that could be compared, so "no changes" (comparisons > 0) is never
    confused with "not enough history" (comparisons == 0)."""
    scope = [PipelineExecution.workspace_id == ctx.workspace_id]
    if pipeline_id:
        scope.append(PipelineExecution.pipeline_id == pipeline_id)
    rows = (
        await session.execute(
            select(
                PipelineExecution.id,
                PipelineExecution.pipeline_id,
                PipelineExecution.created_at,
                PipelineApproval.dataset_checksum,
                PipelineApproval.binding,
                Pipeline.name,
            )
            .join(PipelineApproval, PipelineApproval.id == PipelineExecution.approval_id)
            .join(Pipeline, Pipeline.id == PipelineExecution.pipeline_id)
            .where(*scope)
            .order_by(PipelineExecution.created_at.desc())
            .limit(300)
        )
    ).all()
    last: dict[UUID, tuple[Any, ...]] = {}
    changes: list[dict[str, Any]] = []
    comparisons = 0
    for row in reversed(rows):
        execution_id, pid, created, checksum, binding, name = row
        prev = last.get(pid)
        if prev is not None:
            comparisons += 1
        if prev is not None and prev[3] != checksum:
            diff = compare_schemas(
                (prev[4] or {}).get("actual") or [], (binding or {}).get("actual") or []
            )
            if not diff["identical"]:
                changes.append(
                    {
                        "pipeline_id": pid,
                        "pipeline_name": name,
                        "execution_id": execution_id,
                        "previous_execution_id": prev[0],
                        "at": created,
                        "dataset_name": (binding or {}).get("dataset_name"),
                        "previous_dataset_name": (prev[4] or {}).get("dataset_name"),
                        **diff,
                    }
                )
        last[pid] = row
    return {
        "comparisons": comparisons,
        "runs_observed": len(rows),
        "changes": changes[::-1][:limit],
    }


async def candidates(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext, schedule_id: UUID
) -> dict[str, Any]:
    """Newer workspace datasets that the schedule's plan could run on. Detection only: each one
    needs its own approval before any run (the schedule keeps running on its approved input)."""
    schedule = await session.scalar(
        select(PipelineSchedule).where(
            PipelineSchedule.id == schedule_id, PipelineSchedule.workspace_id == ctx.workspace_id
        )
    )
    if schedule is None:
        raise AppError("Schedule not found.", code="not_found", status_code=404)
    compilable = await pipelines.spec_for_compilation(
        session, ctx, schedule.pipeline_id, schedule.version
    )
    bound = (
        await session.scalar(select(Dataset).where(Dataset.id == schedule.dataset_id))
        if schedule.dataset_id
        else None
    )
    scope = [Dataset.workspace_id == ctx.workspace_id]
    if bound is not None:
        scope += [Dataset.created_at > bound.created_at, Dataset.id != bound.id]
    rows = list(
        await session.scalars(
            select(Dataset).where(*scope).order_by(Dataset.created_at.desc()).limit(20)
        )
    )
    out = []
    for d in rows:
        binding = approvals.evaluate_binding(compilable.spec, d, settings)
        out.append(
            {
                "dataset_id": d.id,
                "name": d.name,
                "created_at": d.created_at,
                "rows": d.row_count,
                "compatible": binding["compatible"],
                "blocking": [
                    f["message"] for f in binding["findings"] if f["severity"] == "blocking"
                ][:5],
                "schema_diff": compare_schemas(binding["expected"], binding["actual"]),
            }
        )
    return {
        "schedule_id": schedule.id,
        "bound_dataset_id": schedule.dataset_id,
        "bound_dataset_name": bound.name if bound else None,
        "candidates": out,
        "note": "Scheduled runs always use the approved input snapshot. To process a newer "
        "dataset, approve the plan for it and attach that approval to the schedule.",
    }
