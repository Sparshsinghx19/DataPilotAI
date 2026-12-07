"""Pipeline schedules (docs/operations.md §Scheduling). Service layer: no FastAPI imports.

A schedule binds one exact approved configuration (pipeline version, approval, target, input
dataset + checksum). It never follows a newer version and never renews an approval: when the
approval stops being valid (expiry, revocation, a new validator/compiler, a stale report, a
policy-context change, changed input data, revoked membership) the next occurrence is *blocked*,
recorded with its reason, and an alert is raised. A person re-authorizes it by attaching a fresh
approval and resuming it explicitly.

Every occurrence is submitted through ``services.executions.create`` (the M6 entry point) on the
authority of the schedule's principal, whose membership and the approval are re-checked there,
and again by the worker before execution.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WRITER_ROLES, WorkspaceContext
from app.core.errors import AppError
from app.db.object_storage import ObjectStorage
from app.execution import states
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.identity import WorkspaceMember
from app.models.operations import (
    PipelineSchedule,
    PipelineScheduleOccurrence,
    PipelineScheduleRevision,
)
from app.models.pipeline import Pipeline
from app.operations import alerts
from app.operations.schedule_calc import ScheduleError, Timing, describe, normalize, occurrences
from app.services import approvals, executions

logger = logging.getLogger(__name__)

RESUMABLE = frozenset({"paused", "blocked", "disabled"})
# check_approval reasons -> stable block codes (shown to users with the reason text).
_BLOCK_CODES = (
    ("revoked", "approval_revoked"),
    ("expired", "approval_expired"),
    ("no longer allowed", "principal_unauthorized"),
    ("dataset was deleted", "input_unavailable"),
    ("dataset changed", "input_changed"),
    ("no longer compatible", "schema_incompatible"),
    ("policy context", "policy_changed"),
    ("stale", "validation_stale"),
    ("no longer the current report", "validation_stale"),
    ("validator was upgraded", "validation_stale"),
    ("compiler was upgraded", "validation_stale"),
    ("artifact", "artifact_changed"),
)
_ALERT_CATEGORY = {
    "approval_revoked": "approval_revoked",
    "approval_expired": "approval_expired",
    "input_unavailable": "input_unavailable",
    "input_changed": "input_unavailable",
    "schema_incompatible": "schema_incompatible",
}
_TRANSIENT_SUBMIT = {"quota_exceeded", "execution_queue_full", "execution_unavailable"}


def _require_scheduling(settings: Settings) -> None:
    """No scheduler process on this deployment: refuse instead of accepting dead schedules."""
    if not settings.scheduling_enabled:
        raise AppError(
            "Scheduling is not available on this deployment (no scheduler service runs). "
            "Existing schedules can still be paused, disabled or archived.",
            code="scheduling_unavailable",
            status_code=503,
        )


def _not_found() -> AppError:
    return AppError("Schedule not found.", code="not_found", status_code=404)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def block_code(reasons: list[str]) -> str:
    for reason in reasons:
        for needle, code in _BLOCK_CODES:
            if needle in reason:
                return code
    return "approval_invalid"


def timing_of(row: PipelineSchedule) -> Timing:
    time_of_day = None
    weekdays: tuple[str, ...] = ()
    if row.kind in {"daily", "weekly"} and row.cron_expression:
        minute, hour, _, _, dow = row.cron_expression.split()
        time_of_day = f"{int(hour):02d}:{int(minute):02d}"
        weekdays = tuple(dow.split(",")) if row.kind == "weekly" else ()
    return Timing(
        kind=row.kind,
        timezone=row.timezone,
        cron_expression=row.cron_expression,
        interval_seconds=row.interval_seconds,
        start_at=_aware(row.start_at),
        end_at=_aware(row.end_at),
        time_of_day=time_of_day,
        weekdays=weekdays,
    )


def _config(row: PipelineSchedule) -> dict[str, Any]:
    timing = asdict(timing_of(row))
    for key in ("start_at", "end_at"):
        timing[key] = timing[key].isoformat() if timing[key] else None
    timing["weekdays"] = list(timing["weekdays"])
    return {
        "name": row.name,
        "pipeline_version_id": str(row.pipeline_version_id),
        "version": row.version,
        "target": row.target,
        "approval_id": str(row.approval_id) if row.approval_id else None,
        "dataset_id": str(row.dataset_id) if row.dataset_id else None,
        "dataset_checksum": row.dataset_checksum,
        "timing": timing,
        "misfire_policy": row.misfire_policy,
        "overlap_policy": row.overlap_policy,
        "principal_user_id": str(row.principal_user_id) if row.principal_user_id else None,
    }


def _revise(
    session: AsyncSession,
    row: PipelineSchedule,
    change: str,
    user: UUID | None,
    *,
    bump: bool = True,
) -> None:
    if bump:
        row.revision += 1
    row.updated_at = datetime.now(UTC)
    row.updated_by_user_id = user
    session.add(
        PipelineScheduleRevision(
            workspace_id=row.workspace_id,
            schedule_id=row.id,
            revision=row.revision,
            change=change,
            config=_config(row),
            changed_by_user_id=user,
        )
    )


def next_after(row: PipelineSchedule, after: datetime) -> datetime | None:
    """Next occurrence after ``after`` and after the last recorded one (an occurrence is never
    produced twice, e.g. when a schedule is resumed before its blocked due time)."""
    last = _aware(row.last_run_at)
    if last is not None and last > after:
        after = last
    found = occurrences(timing_of(row), after=after, count=1)
    return found[0] if found else None


async def body(session: AsyncSession, row: PipelineSchedule, *, preview: int = 5) -> dict[str, Any]:
    timing = timing_of(row)
    now = datetime.now(UTC)
    approval = await session.get(PipelineApproval, row.approval_id) if row.approval_id else None
    expires = _aware(approval.expires_at) if approval else None
    upcoming = (
        occurrences(
            timing,
            after=max(now, _aware(row.next_run_at) or now) - timedelta(microseconds=1),
            count=preview,
        )
        if row.state == "active"
        else []
    )
    pipeline_name = await session.scalar(
        select(Pipeline.name).where(Pipeline.id == row.pipeline_id)
    )
    last = await session.scalar(
        select(PipelineExecution)
        .where(PipelineExecution.schedule_id == row.id)
        .order_by(PipelineExecution.created_at.desc())
        .limit(1)
    )
    return {
        "id": row.id,
        "name": row.name,
        "pipeline_id": row.pipeline_id,
        "pipeline_name": pipeline_name,
        "version": row.version,
        "target": row.target,
        "approval_id": row.approval_id,
        "approval_expires_at": expires,
        "approval_revoked": bool(approval and approval.revoked_at),
        "dataset_id": row.dataset_id,
        "dataset_checksum": row.dataset_checksum,
        "dataset_name": (approval.binding or {}).get("dataset_name") if approval else None,
        "kind": row.kind,
        "description": describe(timing),
        "cron_expression": row.cron_expression,
        "interval_seconds": row.interval_seconds,
        "time_of_day": timing.time_of_day,
        "weekdays": list(timing.weekdays),
        "start_at": row.start_at,
        "end_at": row.end_at,
        "timezone": row.timezone,
        "misfire_policy": row.misfire_policy,
        "overlap_policy": row.overlap_policy,
        "state": row.state,
        "state_code": row.state_code,
        "state_reason": row.state_reason,
        "next_run_at": row.next_run_at if row.state == "active" else None,
        "last_run_at": row.last_run_at,
        "upcoming": [
            {"at": at, "beyond_approval": bool(expires is None or at >= expires)} for at in upcoming
        ],
        "revision": row.revision,
        "principal_user_id": row.principal_user_id,
        "created_by_user_id": row.created_by_user_id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "last_execution": {
            "id": last.id,
            "status": last.status,
            "created_at": last.created_at,
        }
        if last
        else None,
    }


async def _row(
    session: AsyncSession, ctx: WorkspaceContext, schedule_id: UUID, *, lock: bool = False
) -> PipelineSchedule:
    stmt = select(PipelineSchedule).where(
        PipelineSchedule.id == schedule_id,
        PipelineSchedule.workspace_id == ctx.workspace_id,
        PipelineSchedule.state != "archived",
    )
    if lock:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    if row is None:
        raise _not_found()
    return row


def _timing(payload: dict[str, Any], settings: Settings, now: datetime) -> Timing:
    try:
        return normalize(
            Timing(
                kind=payload["kind"],
                timezone=payload.get("timezone") or "UTC",
                cron_expression=payload.get("cron_expression"),
                interval_seconds=payload.get("interval_seconds"),
                start_at=payload.get("start_at"),
                end_at=payload.get("end_at"),
                time_of_day=payload.get("time_of_day"),
                weekdays=tuple(payload.get("weekdays") or ()),
            ),
            min_interval_seconds=settings.schedule_min_interval_seconds,
            now=now,
        )
    except ScheduleError as exc:
        raise AppError(str(exc), code="invalid_schedule", status_code=422) from None


async def _valid_approval(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    approval_id: UUID,
) -> PipelineApproval:
    approval = await approvals.approval_or_404(session, ctx, approval_id)
    reasons, _ = await approvals.check_approval(
        session, storage, settings, approval, user_id=ctx.user_id
    )
    if reasons:
        raise AppError(
            "This approval cannot authorize scheduled runs: " + "; ".join(reasons) + ".",
            code="approval_invalid",
            status_code=409,
        )
    return approval


async def preview(
    session: AsyncSession,
    settings: Settings,
    ctx: WorkspaceContext,
    payload: dict[str, Any],
    approval_id: UUID | None,
    count: int,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    timing = _timing(payload, settings, now)
    expires = None
    if approval_id is not None:
        approval = await approvals.approval_or_404(session, ctx, approval_id)
        expires = _aware(approval.expires_at)
    upcoming = occurrences(timing, after=now, count=count)
    return {
        "description": describe(timing),
        "cron_expression": timing.cron_expression,
        "timezone": timing.timezone,
        "approval_expires_at": expires,
        "occurrences": [
            {"at": at, "beyond_approval": bool(expires is not None and at >= expires)}
            for at in upcoming
        ],
        "covered_by_approval": sum(1 for at in upcoming if expires is not None and at < expires),
    }


async def create(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    payload: dict[str, Any],
) -> dict[str, Any]:
    _require_scheduling(settings)
    now = datetime.now(UTC)
    timing = _timing(payload, settings, now)
    approval = await _valid_approval(session, storage, settings, ctx, payload["approval_id"])
    count = await session.scalar(
        select(func.count())
        .select_from(PipelineSchedule)
        .where(
            PipelineSchedule.workspace_id == ctx.workspace_id,
            PipelineSchedule.state != "archived",
        )
    )
    if int(count or 0) >= settings.schedule_max_per_workspace:
        raise AppError(
            f"This workspace already has {count} schedules; the limit is "
            f"{settings.schedule_max_per_workspace}. Archive one first.",
            code="quota_exceeded",
            status_code=429,
        )
    row = PipelineSchedule(
        workspace_id=ctx.workspace_id,
        pipeline_id=approval.pipeline_id,
        pipeline_version_id=approval.pipeline_version_id,
        version=approval.version,
        target=approval.target,
        approval_id=approval.id,
        dataset_id=approval.dataset_id,
        dataset_checksum=approval.dataset_checksum,
        name=(payload.get("name") or "").strip()[:120]
        or f"Schedule for version {approval.version}",
        kind=timing.kind,
        cron_expression=timing.cron_expression,
        interval_seconds=timing.interval_seconds,
        start_at=timing.start_at,
        end_at=timing.end_at,
        timezone=timing.timezone,
        misfire_policy=payload.get("misfire_policy") or "skip",
        overlap_policy="skip",
        state="active",
        revision=1,
        principal_user_id=ctx.user_id,
        created_by_user_id=ctx.user_id,
    )
    row.next_run_at = next_after(row, now)
    if row.next_run_at is None:
        raise AppError("This schedule has no future run.", code="invalid_schedule", status_code=422)
    session.add(row)
    await session.flush()
    _revise(session, row, "created", ctx.user_id, bump=False)
    await session.commit()
    await session.refresh(row)
    logger.info(
        "schedule created",
        extra={
            "workspace_id": str(ctx.workspace_id),
            "schedule_id": str(row.id),
            "pipeline_id": str(row.pipeline_id),
            "event_type": "schedule_created",
        },
    )
    return await body(session, row)


async def update(
    session: AsyncSession,
    settings: Settings,
    ctx: WorkspaceContext,
    schedule_id: UUID,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Change name, timing or misfire policy. The execution configuration (version, approval,
    dataset) only changes by attaching a new approval."""
    row = await _row(session, ctx, schedule_id, lock=True)
    if row.state == "completed":
        raise AppError(
            "A completed schedule cannot be edited.", code="schedule_completed", status_code=409
        )
    now = datetime.now(UTC)
    if payload.get("kind"):
        timing = _timing(payload, settings, now)
        row.kind = timing.kind
        row.cron_expression = timing.cron_expression
        row.interval_seconds = timing.interval_seconds
        row.start_at = timing.start_at
        row.end_at = timing.end_at
        row.timezone = timing.timezone
        row.next_run_at = next_after(row, now)
    if payload.get("name"):
        row.name = str(payload["name"]).strip()[:120]
    if payload.get("misfire_policy"):
        row.misfire_policy = payload["misfire_policy"]
    _revise(session, row, "updated", ctx.user_id)
    await session.commit()
    await session.refresh(row)
    return await body(session, row)


async def attach_approval(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    schedule_id: UUID,
    approval_id: UUID,
) -> dict[str, Any]:
    """Bind a fresh, currently valid approval (of the same pipeline). The attaching person becomes
    the principal. The schedule's state does not change: a blocked schedule still needs an
    explicit resume."""
    row = await _row(session, ctx, schedule_id, lock=True)
    approval = await _valid_approval(session, storage, settings, ctx, approval_id)
    if approval.pipeline_id != row.pipeline_id:
        raise AppError(
            "The approval belongs to a different pipeline.",
            code="approval_mismatch",
            status_code=409,
        )
    row.approval_id = approval.id
    row.pipeline_version_id = approval.pipeline_version_id
    row.version = approval.version
    row.target = approval.target
    row.dataset_id = approval.dataset_id
    row.dataset_checksum = approval.dataset_checksum
    row.principal_user_id = ctx.user_id
    _revise(session, row, "approval_attached", ctx.user_id)
    await session.commit()
    await session.refresh(row)
    return await body(session, row)


async def set_state(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    schedule_id: UUID,
    action: str,
) -> dict[str, Any]:
    row = await _row(session, ctx, schedule_id, lock=True)
    now = datetime.now(UTC)
    if action in {"pause", "disable"}:
        if row.state not in {"active", "blocked", "paused", "disabled"}:
            raise AppError(
                f"A {row.state} schedule cannot be changed.", code="invalid_state", status_code=409
            )
        row.state = "paused" if action == "pause" else "disabled"
        row.state_code = None
        row.state_reason = None
    elif action == "resume":
        _require_scheduling(settings)
        if row.state not in RESUMABLE:
            raise AppError(
                f"A {row.state} schedule cannot be resumed.", code="invalid_state", status_code=409
            )
        if row.approval_id is None:
            raise AppError(
                "Attach a current approval before resuming.",
                code="approval_invalid",
                status_code=409,
            )
        approval = await _valid_approval(session, storage, settings, ctx, row.approval_id)
        if approval.dataset_checksum != row.dataset_checksum:
            raise AppError(
                "The approval does not match the schedule's input.",
                code="approval_mismatch",
                status_code=409,
            )
        nxt = next_after(row, now)  # no catch-up for the time it was not active
        if nxt is None:
            raise AppError(
                "This schedule has no future run.", code="invalid_schedule", status_code=409
            )
        row.state = "active"
        row.state_code = None
        row.state_reason = None
        row.next_run_at = nxt
        row.principal_user_id = ctx.user_id
        await alerts.auto_resolve(
            session, row.workspace_id, f"schedule:{row.id}:", "Schedule re-authorized and resumed."
        )
    elif action == "archive":
        row.state = "archived"
        row.archived_at = now
        row.next_run_at = None
        await alerts.auto_resolve(
            session, row.workspace_id, f"schedule:{row.id}:", "Schedule archived."
        )
    else:  # pragma: no cover - validated by the route
        raise AppError("Unknown action.", code="invalid_request", status_code=422)
    _revise(session, row, action, ctx.user_id)
    await session.commit()
    await session.refresh(row)
    logger.info(
        "schedule state changed",
        extra={"schedule_id": str(row.id), "event_type": f"schedule_{action}", "status": row.state},
    )
    return await body(session, row)


async def list_schedules(
    session: AsyncSession,
    ctx: WorkspaceContext,
    *,
    pipeline_id: UUID | None,
    state: str | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    scope = [PipelineSchedule.workspace_id == ctx.workspace_id]
    scope.append(PipelineSchedule.state == state if state else PipelineSchedule.state != "archived")
    if pipeline_id:
        scope.append(PipelineSchedule.pipeline_id == pipeline_id)
    total = await session.scalar(select(func.count()).select_from(PipelineSchedule).where(*scope))
    rows = await session.scalars(
        select(PipelineSchedule)
        .where(*scope)
        .order_by(PipelineSchedule.created_at.desc(), PipelineSchedule.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [await body(session, r, preview=3) for r in rows],
        "total": int(total or 0),
        "offset": offset,
        "limit": limit,
    }


async def get(session: AsyncSession, ctx: WorkspaceContext, schedule_id: UUID) -> dict[str, Any]:
    return await body(session, await _row(session, ctx, schedule_id), preview=10)


def occurrence_body(
    occ: PipelineScheduleOccurrence, execution: PipelineExecution | None
) -> dict[str, Any]:
    return {
        "id": occ.id,
        "schedule_id": occ.schedule_id,
        "scheduled_for": occ.scheduled_for,
        "trigger": occ.trigger,
        "status": occ.status,
        "reason_code": occ.reason_code,
        "reason": occ.reason,
        "schedule_revision": occ.schedule_revision,
        "approval_id": occ.approval_id,
        "attempts": occ.attempts,
        "created_at": occ.created_at,
        "resolved_at": occ.resolved_at,
        "execution_id": execution.id if execution else None,
        "execution_status": execution.status if execution else None,
    }


async def list_occurrences(
    session: AsyncSession, ctx: WorkspaceContext, schedule_id: UUID, offset: int, limit: int
) -> dict[str, Any]:
    row = await _row(session, ctx, schedule_id)
    scope = [
        PipelineScheduleOccurrence.schedule_id == row.id,
        PipelineScheduleOccurrence.workspace_id == ctx.workspace_id,
    ]
    total = await session.scalar(
        select(func.count()).select_from(PipelineScheduleOccurrence).where(*scope)
    )
    result = await session.execute(
        select(PipelineScheduleOccurrence, PipelineExecution)
        .outerjoin(
            PipelineExecution, PipelineExecution.occurrence_id == PipelineScheduleOccurrence.id
        )
        .where(*scope)
        .order_by(PipelineScheduleOccurrence.scheduled_for.desc(), PipelineScheduleOccurrence.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [occurrence_body(o, e) for o, e in result.all()],
        "total": int(total or 0),
        "offset": offset,
        "limit": limit,
    }


async def run_now(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    ctx: WorkspaceContext,
    schedule_id: UUID,
    instance: str = "api",
) -> dict[str, Any]:
    """Submit one occurrence now, on the requesting person's authority. Same checks as a
    scheduled occurrence (approval, membership, overlap, quotas); never bypasses them."""
    row = await _row(session, ctx, schedule_id)
    if row.state not in {"active", "paused", "disabled"}:
        raise AppError(
            f"A {row.state} schedule cannot run"
            + (": " + row.state_reason if row.state_reason else "."),
            code="invalid_state",
            status_code=409,
        )
    occ = PipelineScheduleOccurrence(
        workspace_id=row.workspace_id,
        schedule_id=row.id,
        scheduled_for=datetime.now(UTC),
        trigger="manual",
        schedule_revision=row.revision,
        approval_id=row.approval_id,
        status="pending",
        requested_by_user_id=ctx.user_id,
        claimed_at=datetime.now(UTC),
        claimed_by=instance,
        attempts=1,
    )
    session.add(occ)
    await session.commit()
    await submit(session, storage, settings, occ.id)
    result = await session.execute(
        select(PipelineScheduleOccurrence, PipelineExecution)
        .outerjoin(
            PipelineExecution, PipelineExecution.occurrence_id == PipelineScheduleOccurrence.id
        )
        .where(PipelineScheduleOccurrence.id == occ.id)
    )
    o, e = result.one()
    return occurrence_body(o, e)


# -------------------------------------------------------------------------------- submission


async def _finish_occurrence(
    session: AsyncSession,
    occ: PipelineScheduleOccurrence,
    status: str,
    code: str | None = None,
    reason: str | None = None,
) -> None:
    occ.status = status
    occ.reason_code = code
    occ.reason = (reason or "")[:1000] or None
    occ.resolved_at = datetime.now(UTC)
    await session.commit()
    logger.info(
        "schedule occurrence resolved",
        extra={
            "workspace_id": str(occ.workspace_id),
            "schedule_id": str(occ.schedule_id),
            "occurrence_id": str(occ.id),
            "event_type": "occurrence_" + status,
            "status": status,
            "error_category": code,
        },
    )


async def _block(
    session: AsyncSession,
    schedule: PipelineSchedule,
    occ: PipelineScheduleOccurrence,
    code: str,
    reason: str,
) -> None:
    schedule.state = "blocked"
    schedule.state_code = code
    schedule.state_reason = reason[:1000]
    await _finish_occurrence(session, occ, "blocked", code, reason)
    await alerts.raise_alert(
        session,
        alerts.AlertSpec(
            workspace_id=schedule.workspace_id,
            fingerprint=f"schedule:{schedule.id}:blocked:{code}",
            category=_ALERT_CATEGORY.get(code, "schedule_blocked"),
            severity="critical",
            title=f"Schedule “{schedule.name}” is blocked",
            message=f"A scheduled run was not started: {reason}",
            remediation=(
                "Nothing runs until the schedule is re-authorized. Re-validate the plan if "
                "needed, approve the configuration again (a new approval is required; expired "
                "or revoked approvals are never renewed automatically), attach it to the "
                "schedule and resume it."
            ),
            pipeline_id=schedule.pipeline_id,
            schedule_id=schedule.id,
            dataset_id=schedule.dataset_id,
            details={"code": code, "occurrence_id": str(occ.id)},
        ),
    )


async def submit(
    session: AsyncSession, storage: ObjectStorage, settings: Settings, occurrence_id: UUID
) -> str:
    """Re-check every prerequisite of one claimed occurrence and submit it through the M6
    execution service. Returns the occurrence status. Idempotent: the execution's idempotency
    key and unique ``occurrence_id`` make a repeated submission return the same run."""
    occ = await session.get(PipelineScheduleOccurrence, occurrence_id)
    if occ is None or occ.status != "pending":
        return occ.status if occ else "missing"
    schedule = await session.scalar(
        select(PipelineSchedule).where(PipelineSchedule.id == occ.schedule_id).with_for_update()
    )
    if schedule is None:  # pragma: no cover - cascades with the occurrence
        return "missing"
    existing = await session.scalar(
        select(PipelineExecution).where(PipelineExecution.occurrence_id == occ.id)
    )
    if existing is not None:  # submitted before a crash: just record it
        schedule.last_run_at = existing.created_at
        await _finish_occurrence(session, occ, "submitted")
        return "submitted"
    # A schedule whose last occurrence was just recorded is "completed"; that occurrence was
    # recorded while it was active and still runs. Paused, disabled, blocked or archived
    # schedules skip what is pending.
    if occ.trigger == "scheduled" and schedule.state not in {"active", "completed"}:
        await _finish_occurrence(
            session, occ, "skipped", "schedule_inactive", f"The schedule is {schedule.state}."
        )
        return "skipped"
    principal = occ.requested_by_user_id if occ.trigger == "manual" else schedule.principal_user_id
    role = (
        await session.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == schedule.workspace_id,
                WorkspaceMember.user_id == principal,
            )
        )
        if principal
        else None
    )
    if role not in WRITER_ROLES:
        await _block(
            session,
            schedule,
            occ,
            "principal_unauthorized",
            "The person on whose authority this schedule runs is no longer allowed to run "
            "pipelines in this workspace.",
        )
        return "blocked"
    approval = (
        await session.get(PipelineApproval, schedule.approval_id) if schedule.approval_id else None
    )
    if approval is None or approval.workspace_id != schedule.workspace_id:
        await _block(session, schedule, occ, "approval_missing", "The schedule has no approval.")
        return "blocked"
    occ.approval_id = approval.id
    reasons, _ = await approvals.check_approval(
        session, storage, settings, approval, user_id=principal
    )
    if not reasons and approval.dataset_checksum != schedule.dataset_checksum:
        reasons = ["the approval does not match the schedule's input"]
    if reasons:
        await _block(session, schedule, occ, block_code(reasons), "; ".join(reasons) + ".")
        return "blocked"
    active = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(
            PipelineExecution.schedule_id == schedule.id,
            PipelineExecution.status.in_(states.ACTIVE),
        )
    )
    if int(active or 0) > 0:
        await _finish_occurrence(
            session,
            occ,
            "skipped",
            "overlap",
            "The previous run of this schedule is still in progress (overlap policy: skip).",
        )
        return "skipped"
    ctx = WorkspaceContext(workspace_id=schedule.workspace_id, user_id=principal, role=role)  # type: ignore[arg-type]
    schedule_id, occ_id, workspace_id = schedule.id, occ.id, schedule.workspace_id
    name, pipeline_id = schedule.name, schedule.pipeline_id
    await session.commit()  # release the schedule lock before the execution transaction
    try:
        await executions.create(
            session,
            storage,
            settings,
            ctx,
            approval.id,
            f"schedule-occurrence:{occ_id}",
            trigger="scheduled" if occ.trigger == "scheduled" else "manual",
            schedule_id=schedule_id,
            occurrence_id=occ_id,
        )
    except AppError as exc:
        await session.rollback()
        occ = await session.get(PipelineScheduleOccurrence, occ_id)
        schedule = await session.get(PipelineSchedule, schedule_id)
        assert occ is not None  # noqa: S101
        assert schedule is not None  # noqa: S101
        if exc.code in _TRANSIENT_SUBMIT:
            await _finish_occurrence(session, occ, "skipped", exc.code, exc.message)
            await alerts.raise_alert(
                session,
                alerts.AlertSpec(
                    workspace_id=workspace_id,
                    fingerprint=f"schedule:{schedule_id}:skipped:{exc.code}",
                    category="schedule_skipped",
                    severity="warning",
                    title=f"A run of “{name}” was skipped",
                    message=exc.message,
                    remediation="Wait for active runs to finish or raise the workspace limit; "
                    "the next occurrence runs normally.",
                    pipeline_id=pipeline_id,
                    schedule_id=schedule_id,
                ),
            )
            return "skipped"
        if exc.code == "approval_invalid":
            await _block(session, schedule, occ, "approval_invalid", exc.message)
            return "blocked"
        await _finish_occurrence(session, occ, "failed", exc.code, exc.message)
        return "failed"
    occ = await session.get(PipelineScheduleOccurrence, occ_id)
    schedule = await session.get(PipelineSchedule, schedule_id)
    assert occ is not None  # noqa: S101
    assert schedule is not None  # noqa: S101
    schedule.last_run_at = datetime.now(UTC)
    await _finish_occurrence(session, occ, "submitted")
    return "submitted"


async def claim_and_submit(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    occurrence_id: UUID,
    instance: str,
) -> str | None:
    """Claim a pending occurrence (lease) and submit it. Returns None if another scheduler
    holds it."""
    from sqlalchemy import or_, update

    now = datetime.now(UTC)
    lease = now - timedelta(seconds=settings.schedule_claim_lease_seconds)
    result = await session.execute(
        update(PipelineScheduleOccurrence)
        .where(
            PipelineScheduleOccurrence.id == occurrence_id,
            PipelineScheduleOccurrence.status == "pending",
            or_(
                PipelineScheduleOccurrence.claimed_at.is_(None),
                PipelineScheduleOccurrence.claimed_at < lease,
            ),
        )
        .values(
            claimed_at=now,
            claimed_by=instance[:64],
            attempts=PipelineScheduleOccurrence.attempts + 1,
        )
        .returning(PipelineScheduleOccurrence.attempts)
    )
    attempts = result.scalar_one_or_none()
    await session.commit()
    if attempts is None:
        return None
    if attempts > 5:
        occ = await session.get(PipelineScheduleOccurrence, occurrence_id)
        if occ is not None:
            await _finish_occurrence(
                session,
                occ,
                "failed",
                "submission_failed",
                "The run could not be submitted after repeated attempts.",
            )
        return "failed"
    try:
        return await submit(session, storage, settings, occurrence_id)
    except IntegrityError:
        await session.rollback()
        return await submit(session, storage, settings, occurrence_id)
