"""Operations monitor (docs/operations.md §Alerts, §Quality rules). Run by the scheduler.

Deterministic evaluation of *finished* runs (each exactly once, tracked by
``pipeline_executions.alerts_evaluated_at``) and of schedule/infrastructure conditions:

* built-in alerts: failed and timed-out runs, retries exhausted on infrastructure errors;
  auto-resolved when a later run of the same pipeline version succeeds (recovery evidence);
* monitoring rules (workspace thresholds, separate from a plan's failure policy — a run that
  completed under reject-and-continue stays succeeded even when a rule fires);
* approvals of active schedules that expire soon;
* queued runs with no live worker;
* retention of resolved alerts and old occurrences.
"""

from __future__ import annotations

import logging
import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.execution import states
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.operations import (
    MonitoringRule,
    OperationalAlert,
    PipelineSchedule,
    PipelineScheduleOccurrence,
)
from app.models.pipeline import Pipeline
from app.operations import alerts, heartbeat

logger = logging.getLogger(__name__)
_BATCH = 100
_BASELINE_RUNS = 10


def _pct(bps: int | float) -> str:
    return f"{bps / 100:.2f}%"


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


async def sweep(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> dict[str, int]:
    counts = {"evaluated": 0}
    async with sessions() as session:
        ids = list(
            await session.scalars(
                select(PipelineExecution.id)
                .where(
                    PipelineExecution.alerts_evaluated_at.is_(None),
                    PipelineExecution.status.in_(states.TERMINAL),
                )
                .order_by(PipelineExecution.finished_at)
                .limit(_BATCH)
            )
        )
    for execution_id in ids:
        async with sessions() as session:
            row = await session.get(PipelineExecution, execution_id)
            if row is None or row.alerts_evaluated_at is not None:
                continue
            try:
                await evaluate_execution(session, row)
            except Exception:
                await session.rollback()
                logger.exception(
                    "alert evaluation failed", extra={"execution_id": str(execution_id)}
                )
            row = await session.get(PipelineExecution, execution_id)
            if row is not None:
                row.alerts_evaluated_at = datetime.now(UTC)
                await session.commit()
                counts["evaluated"] += 1
    async with sessions() as session:
        await approval_expiry(session, settings)
    async with sessions() as session:
        await worker_availability(session, settings)
    async with sessions() as session:
        await retention(session, settings)
    return counts


# ------------------------------------------------------------------------- finished executions


async def _pipeline_name(session: AsyncSession, row: PipelineExecution) -> str:
    name = await session.scalar(select(Pipeline.name).where(Pipeline.id == row.pipeline_id))
    return f"{name or 'Pipeline'} v{row.version}"


async def evaluate_execution(session: AsyncSession, row: PipelineExecution) -> None:
    label = await _pipeline_name(session, row)
    base = f"pipeline:{row.pipeline_id}:v{row.version}"
    refs: dict[str, Any] = {
        "workspace_id": row.workspace_id,
        "pipeline_id": row.pipeline_id,
        "execution_id": row.id,
        "schedule_id": row.schedule_id,
        "dataset_id": row.dataset_id,
    }
    if row.status in {"failed", "timed_out"}:
        code = row.failure_code or row.status
        category, title = "execution_failed", f"{label} failed"
        remediation = (
            "Open the execution to see the failure reason. Deterministic failures (data or "
            "plan problems) recur on the same input: fix the data or revise and re-approve the "
            "plan rather than retrying."
        )
        if row.status == "timed_out":
            category, title = "execution_timeout", f"{label} timed out"
            remediation = (
                "The run exceeded its approved time limit. Investigate the input size; limits "
                "only change through configuration and a new approval."
            )
        elif code == "infrastructure_unavailable":
            category, title = "repeated_transient_failure", f"{label}: retries exhausted"
            remediation = (
                "The execution infrastructure was unavailable for every attempt. Check that the "
                "worker, Docker and storage are running, then retry the run."
            )
        elif code == "approval_invalid":
            remediation = (
                "The approval stopped being valid before the run started. Review why (expiry, "
                "revocation, changed input, policy or validation), then approve again."
            )
        await alerts.raise_alert(
            session,
            alerts.AlertSpec(
                fingerprint=f"{base}:failed:{code}",
                category=category,
                severity="critical" if row.trigger == "scheduled" else "warning",
                title=title,
                message=(row.failure_reason or "The run failed.")[:600],
                remediation=remediation,
                details={"failure_code": code, "trigger": row.trigger},
                **refs,
            ),
        )
        return
    if row.status not in {"succeeded", "succeeded_with_warnings"}:
        return  # cancelled: a person decided; no alert
    resolved = await alerts.auto_resolve(
        session,
        row.workspace_id,
        f"{base}:failed:",
        f"A later run of this pipeline version succeeded (execution {row.id}).",
    )
    if resolved:
        await session.commit()
    rules = list(
        await session.scalars(
            select(MonitoringRule).where(
                MonitoringRule.workspace_id == row.workspace_id,
                MonitoringRule.enabled.is_(True),
                or_(
                    MonitoringRule.pipeline_id.is_(None),
                    MonitoringRule.pipeline_id == row.pipeline_id,
                ),
            )
        )
    )
    for rule in rules:
        verdict = await _evaluate_rule(session, rule, row)
        fingerprint = f"rule:{rule.id}:{base}"
        if verdict is None:
            continue  # not measurable for this run (e.g. insufficient baseline)
        fired, message, details = verdict
        if fired:
            await alerts.raise_alert(
                session,
                alerts.AlertSpec(
                    fingerprint=fingerprint,
                    category=_RULE_CATEGORY[rule.kind],
                    severity=rule.severity,
                    title=f"{label}: {_RULE_TITLE[rule.kind]}",
                    message=message,
                    remediation=(
                        "This is a monitoring threshold, not the pipeline's failure policy: "
                        "the run's status is unchanged. Inspect the run's rejected records and "
                        "input; change the plan's failure policy only through a new version and "
                        "approval."
                    ),
                    rule_id=rule.id,
                    details=details,
                    **refs,
                ),
            )
        elif await alerts.auto_resolve(
            session,
            row.workspace_id,
            fingerprint,
            f"Within the monitoring threshold again in execution {row.id}.",
        ):
            await session.commit()


_RULE_CATEGORY = {
    "rejection_rate": "quality_threshold",
    "null_percentage": "quality_threshold",
    "empty_output": "empty_output",
    "empty_input": "empty_input",
    "volume_change": "volume_change",
}
_RULE_TITLE = {
    "rejection_rate": "rejection rate above threshold",
    "null_percentage": "empty values above threshold",
    "empty_output": "empty output",
    "empty_input": "empty input",
    "volume_change": "input volume changed",
}


async def _evaluate_rule(
    session: AsyncSession, rule: MonitoringRule, row: PipelineExecution
) -> tuple[bool, str, dict[str, Any]] | None:
    """(fired, message, details), or None when the run has no measurement for this rule."""
    threshold = rule.threshold_bps or 0
    if rule.kind == "rejection_rate":
        if not row.input_rows or row.rejected_rows is None:
            return None
        rate = row.rejected_rows * 10_000 / row.input_rows
        return (
            rate > threshold,
            f"{row.rejected_rows} of {row.input_rows} input rows were rejected "
            f"({_pct(rate)}); the monitoring threshold is {_pct(threshold)}.",
            {"measured_bps": round(rate, 2), "threshold_bps": threshold},
        )
    if rule.kind == "empty_output":
        if row.output_rows is None:
            return None
        return (
            row.output_rows == 0,
            "The run produced no output rows.",
            {"output_rows": row.output_rows},
        )
    if rule.kind == "empty_input":
        if row.input_rows is None:
            return None
        return (row.input_rows == 0, "The input had no data rows.", {"input_rows": row.input_rows})
    if rule.kind == "volume_change":
        if row.input_rows is None:
            return None
        previous = [
            int(v or 0)
            for v in await session.scalars(
                select(PipelineExecution.input_rows)
                .where(
                    PipelineExecution.pipeline_version_id == row.pipeline_version_id,
                    PipelineExecution.workspace_id == row.workspace_id,
                    PipelineExecution.status.in_(("succeeded", "succeeded_with_warnings")),
                    PipelineExecution.input_rows.is_not(None),
                    PipelineExecution.id != row.id,
                    PipelineExecution.finished_at < row.finished_at,
                )
                .order_by(PipelineExecution.finished_at.desc())
                .limit(_BASELINE_RUNS)
            )
        ]
        if len(previous) < max(1, rule.min_baseline_runs):
            return None  # insufficient comparable history: no verdict
        baseline = statistics.median(previous)
        if baseline <= 0:
            return None
        change = abs(row.input_rows - baseline) * 10_000 / baseline
        return (
            change > threshold,
            f"Input volume was {row.input_rows} rows against a baseline median of "
            f"{baseline:g} over the previous {len(previous)} successful runs of this version "
            f"({_pct(change)} change; threshold {_pct(threshold)}).",
            {
                "baseline_median": baseline,
                "baseline_runs": len(previous),
                "change_bps": round(change, 2),
            },
        )
    if rule.kind == "null_percentage":
        nulls = (row.metrics or {}).get("output_null_counts")
        if not isinstance(nulls, dict) or not row.output_rows:
            return None
        columns = [rule.column] if rule.column else list(nulls)
        worst: tuple[str, float] | None = None
        for column in columns:
            if column not in nulls:
                continue
            pct = int(nulls[column]) * 10_000 / row.output_rows
            if worst is None or pct > worst[1]:
                worst = (column, pct)
        if worst is None:
            return None
        return (
            worst[1] > threshold,
            f"Column {worst[0]!r} is empty in {_pct(worst[1])} of output rows; the threshold "
            f"is {_pct(threshold)}.",
            {"column": worst[0], "measured_bps": round(worst[1], 2), "threshold_bps": threshold},
        )
    return None


# ------------------------------------------------------------------------ schedule conditions


async def approval_expiry(session: AsyncSession, settings: Settings) -> None:
    now = datetime.now(UTC)
    horizon = now + timedelta(hours=settings.schedule_approval_warning_hours)
    rows = (
        await session.execute(
            select(PipelineSchedule, PipelineApproval)
            .join(PipelineApproval, PipelineApproval.id == PipelineSchedule.approval_id)
            .where(PipelineSchedule.state == "active")
            .limit(500)
        )
    ).all()
    for schedule, approval in rows:
        prefix = f"schedule:{schedule.id}:approval_expiring:"
        expires = _aware(approval.expires_at)
        if approval.revoked_at is None and now < expires <= horizon:
            await alerts.raise_alert(
                session,
                alerts.AlertSpec(
                    workspace_id=schedule.workspace_id,
                    fingerprint=prefix + str(approval.id),
                    category="approval_expiring",
                    severity="warning",
                    title=f"Approval for “{schedule.name}” expires soon",
                    message=f"The approval expires at {expires.isoformat()}. Occurrences after "
                    "that are blocked until a new approval is attached.",
                    remediation="Approve the configuration again and attach the new approval to "
                    "the schedule. Approvals are never extended automatically.",
                    pipeline_id=schedule.pipeline_id,
                    schedule_id=schedule.id,
                ),
            )
        elif await alerts.auto_resolve(
            session,
            schedule.workspace_id,
            prefix,
            "The schedule's approval is no longer about to expire.",
        ):
            await session.commit()


async def worker_availability(session: AsyncSession, settings: Settings) -> None:
    now = datetime.now(UTC)
    beat = await heartbeat.latest(session, "worker")
    fresh = beat is not None and now - _aware(beat.last_seen_at) <= timedelta(
        seconds=settings.operations_heartbeat_stale_seconds
    )
    if fresh:
        rows = await session.execute(
            update(OperationalAlert)
            .where(
                OperationalAlert.fingerprint == "infrastructure:worker_unavailable",
                OperationalAlert.status != "resolved",
            )
            .values(
                status="resolved",
                resolved_at=now,
                resolution_reason="An execution worker is reporting again.",
            )
        )
        if rows.rowcount:  # type: ignore[attr-defined]
            await session.commit()
        return
    waiting_since = now - timedelta(seconds=settings.operations_heartbeat_stale_seconds)
    workspaces = list(
        await session.scalars(
            select(PipelineExecution.workspace_id)
            .where(
                PipelineExecution.status == "queued", PipelineExecution.created_at < waiting_since
            )
            .distinct()
            .limit(200)
        )
    )
    for workspace_id in workspaces:
        await alerts.raise_alert(
            session,
            alerts.AlertSpec(
                workspace_id=workspace_id,
                fingerprint="infrastructure:worker_unavailable",
                category="worker_unavailable",
                severity="critical",
                title="Runs are waiting: no execution worker is available",
                message="Queued runs are not being picked up because no execution worker has "
                "reported recently. They run once a worker is available.",
                remediation="Start the execution worker (see the operations guide). Queued runs "
                "are kept; nothing is lost.",
            ),
        )


async def retention(session: AsyncSession, settings: Settings) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=settings.operations_retention_days)
    old_alerts = (
        select(OperationalAlert.id)
        .where(OperationalAlert.status == "resolved", OperationalAlert.resolved_at < cutoff)
        .limit(500)
    )
    await session.execute(delete(OperationalAlert).where(OperationalAlert.id.in_(old_alerts)))
    old_occurrences = (
        select(PipelineScheduleOccurrence.id)
        .where(
            and_(
                PipelineScheduleOccurrence.status != "pending",
                PipelineScheduleOccurrence.created_at < cutoff,
            )
        )
        .limit(500)
    )
    await session.execute(
        delete(PipelineScheduleOccurrence).where(PipelineScheduleOccurrence.id.in_(old_occurrences))
    )
    await session.commit()
