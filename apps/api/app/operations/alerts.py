"""Operational alerts (docs/operations.md §Alerts).

An alert is identified by a stable *fingerprint* (category + affected resource + cause). While an
alert with that fingerprint is unresolved, repeats increment ``occurrence_count`` and move
``last_seen_at`` instead of creating new rows (the partial unique index guarantees one). After it
is resolved, the next occurrence opens a new alert: a new incident.

Lifecycle: open -> acknowledged (someone is looking; the problem is not fixed) -> resolved (by a
person, or automatically only when there is reliable recovery evidence, e.g. a later run of the
same pipeline version succeeded). Messages never contain record values, credentials or
infrastructure details.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.models.operations import OperationalAlert

logger = logging.getLogger(__name__)

CATEGORIES = (
    "execution_failed",
    "execution_timeout",
    "repeated_transient_failure",
    "schedule_blocked",
    "schedule_skipped",
    "approval_expiring",
    "approval_expired",
    "approval_revoked",
    "input_unavailable",
    "schema_incompatible",
    "quality_threshold",
    "empty_output",
    "empty_input",
    "volume_change",
    "worker_unavailable",
)


@dataclass
class AlertSpec:
    workspace_id: UUID
    fingerprint: str
    category: str
    severity: str
    title: str
    message: str
    remediation: str
    pipeline_id: UUID | None = None
    schedule_id: UUID | None = None
    execution_id: UUID | None = None
    dataset_id: UUID | None = None
    rule_id: UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)


async def _open(
    session: AsyncSession, workspace_id: UUID, fingerprint: str
) -> OperationalAlert | None:
    return await session.scalar(
        select(OperationalAlert)
        .where(
            OperationalAlert.workspace_id == workspace_id,
            OperationalAlert.fingerprint == fingerprint,
            OperationalAlert.status != "resolved",
        )
        .with_for_update()
    )


async def raise_alert(session: AsyncSession, spec: AlertSpec) -> OperationalAlert:
    """Open an alert or record a repeat of the unresolved one with the same fingerprint.
    Commits."""
    now = datetime.now(UTC)
    for _ in range(2):
        row = await _open(session, spec.workspace_id, spec.fingerprint)
        if row is not None:
            row.occurrence_count += 1
            row.last_seen_at = now
            row.message = spec.message[:2000]
            row.severity = _max_severity(row.severity, spec.severity)
            row.execution_id = spec.execution_id or row.execution_id
            row.details = {**(row.details or {}), **spec.details}
            await session.commit()
            return row
        row = OperationalAlert(
            workspace_id=spec.workspace_id,
            fingerprint=spec.fingerprint[:200],
            category=spec.category,
            severity=spec.severity,
            status="open",
            title=spec.title[:200],
            message=spec.message[:2000],
            remediation=spec.remediation[:2000],
            pipeline_id=spec.pipeline_id,
            schedule_id=spec.schedule_id,
            execution_id=spec.execution_id,
            dataset_id=spec.dataset_id,
            rule_id=spec.rule_id,
            details=spec.details,
            occurrence_count=1,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(row)
        try:
            await session.commit()
        except IntegrityError:  # a concurrent writer opened it first: record a repeat
            await session.rollback()
            continue
        logger.info(
            "operational alert opened",
            extra={
                "workspace_id": str(spec.workspace_id),
                "event_type": "alert_opened",
                "category": spec.category,
                "severity": spec.severity,
                "alert_id": str(row.id),
            },
        )
        return row
    raise RuntimeError("alert could not be recorded")  # pragma: no cover


_ORDER = {"info": 0, "warning": 1, "critical": 2}


def _max_severity(a: str, b: str) -> str:
    return a if _ORDER.get(a, 0) >= _ORDER.get(b, 0) else b


async def auto_resolve(
    session: AsyncSession, workspace_id: UUID, fingerprint_prefix: str, reason: str
) -> int:
    """Resolve unresolved alerts whose fingerprint starts with ``prefix`` (recovery evidence).
    Does not commit."""
    rows = list(
        await session.scalars(
            select(OperationalAlert).where(
                OperationalAlert.workspace_id == workspace_id,
                OperationalAlert.status != "resolved",
                OperationalAlert.fingerprint.startswith(fingerprint_prefix, autoescape=True),
            )
        )
    )
    now = datetime.now(UTC)
    for row in rows:
        row.status = "resolved"
        row.resolved_at = now
        row.resolution_reason = reason[:500]
    return len(rows)


# ------------------------------------------------------------------------------- user actions


def body(row: OperationalAlert) -> dict[str, Any]:
    return {
        "id": row.id,
        "fingerprint": row.fingerprint,
        "category": row.category,
        "severity": row.severity,
        "status": row.status,
        "title": row.title,
        "message": row.message,
        "remediation": row.remediation,
        "pipeline_id": row.pipeline_id,
        "schedule_id": row.schedule_id,
        "execution_id": row.execution_id,
        "dataset_id": row.dataset_id,
        "rule_id": row.rule_id,
        "details": row.details or {},
        "occurrence_count": row.occurrence_count,
        "first_seen_at": row.first_seen_at,
        "last_seen_at": row.last_seen_at,
        "acknowledged_at": row.acknowledged_at,
        "acknowledged_by_user_id": row.acknowledged_by_user_id,
        "resolved_at": row.resolved_at,
        "resolved_by_user_id": row.resolved_by_user_id,
        "resolution_reason": row.resolution_reason,
    }


async def _alert(session: AsyncSession, ctx: WorkspaceContext, alert_id: UUID) -> OperationalAlert:
    row = await session.scalar(
        select(OperationalAlert)
        .where(OperationalAlert.id == alert_id, OperationalAlert.workspace_id == ctx.workspace_id)
        .with_for_update()
    )
    if row is None:
        raise AppError("Alert not found.", code="not_found", status_code=404)
    return row


async def list_alerts(
    session: AsyncSession,
    ctx: WorkspaceContext,
    *,
    status: str | None,
    severity: str | None,
    category: str | None,
    pipeline_id: UUID | None,
    schedule_id: UUID | None,
    execution_id: UUID | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    scope = [OperationalAlert.workspace_id == ctx.workspace_id]
    if status == "unresolved":
        scope.append(OperationalAlert.status != "resolved")
    elif status:
        scope.append(OperationalAlert.status == status)
    if severity:
        scope.append(OperationalAlert.severity == severity)
    if category:
        scope.append(OperationalAlert.category == category)
    if pipeline_id:
        scope.append(OperationalAlert.pipeline_id == pipeline_id)
    if schedule_id:
        scope.append(OperationalAlert.schedule_id == schedule_id)
    if execution_id:
        scope.append(OperationalAlert.execution_id == execution_id)
    total = await session.scalar(select(func.count()).select_from(OperationalAlert).where(*scope))
    rows = await session.scalars(
        select(OperationalAlert)
        .where(*scope)
        .order_by(OperationalAlert.last_seen_at.desc(), OperationalAlert.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [body(r) for r in rows],
        "total": int(total or 0),
        "offset": offset,
        "limit": limit,
    }


async def counts(session: AsyncSession, ctx: WorkspaceContext) -> dict[str, Any]:
    rows = await session.execute(
        select(OperationalAlert.status, OperationalAlert.severity, func.count())
        .where(
            OperationalAlert.workspace_id == ctx.workspace_id,
            OperationalAlert.status != "resolved",
        )
        .group_by(OperationalAlert.status, OperationalAlert.severity)
    )
    by_severity = {"info": 0, "warning": 0, "critical": 0}
    open_count = acknowledged = 0
    for status, severity, n in rows.all():
        by_severity[severity] = by_severity.get(severity, 0) + int(n)
        if status == "open":
            open_count += int(n)
        else:
            acknowledged += int(n)
    return {"open": open_count, "acknowledged": acknowledged, "by_severity": by_severity}


async def get(session: AsyncSession, ctx: WorkspaceContext, alert_id: UUID) -> dict[str, Any]:
    return body(await _alert(session, ctx, alert_id))


async def acknowledge(
    session: AsyncSession, ctx: WorkspaceContext, alert_id: UUID
) -> dict[str, Any]:
    row = await _alert(session, ctx, alert_id)
    if row.status == "resolved":
        raise AppError("This alert is already resolved.", code="alert_resolved", status_code=409)
    if row.status == "open":
        row.status = "acknowledged"
        row.acknowledged_at = datetime.now(UTC)
        row.acknowledged_by_user_id = ctx.user_id
        await session.commit()
    return body(row)


async def resolve(
    session: AsyncSession, ctx: WorkspaceContext, alert_id: UUID, reason: str
) -> dict[str, Any]:
    row = await _alert(session, ctx, alert_id)
    if row.status != "resolved":
        row.status = "resolved"
        row.resolved_at = datetime.now(UTC)
        row.resolved_by_user_id = ctx.user_id
        row.resolution_reason = reason[:500]
        await session.commit()
    return body(row)
