"""Monitoring rules (docs/operations.md §Quality rules): workspace thresholds that raise alerts.

They never change a pipeline's behaviour or a run's status; the plan's failure policy is the only
thing that fails a run on rejected records.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.models.operations import MonitoringRule
from app.models.pipeline import Pipeline


def _bps(percent: float | None) -> int | None:
    return None if percent is None else round(percent * 100)


async def body(session: AsyncSession, row: MonitoringRule) -> dict[str, Any]:
    name = (
        await session.scalar(select(Pipeline.name).where(Pipeline.id == row.pipeline_id))
        if row.pipeline_id
        else None
    )
    return {
        "id": row.id,
        "kind": row.kind,
        "pipeline_id": row.pipeline_id,
        "pipeline_name": name,
        "threshold_percent": None if row.threshold_bps is None else row.threshold_bps / 100,
        "column": row.column,
        "min_baseline_runs": row.min_baseline_runs,
        "severity": row.severity,
        "enabled": row.enabled,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _row(session: AsyncSession, ctx: WorkspaceContext, rule_id: UUID) -> MonitoringRule:
    row = await session.scalar(
        select(MonitoringRule).where(
            MonitoringRule.id == rule_id, MonitoringRule.workspace_id == ctx.workspace_id
        )
    )
    if row is None:
        raise AppError("Monitoring rule not found.", code="not_found", status_code=404)
    return row


async def list_rules(session: AsyncSession, ctx: WorkspaceContext) -> list[dict[str, Any]]:
    rows = await session.scalars(
        select(MonitoringRule)
        .where(MonitoringRule.workspace_id == ctx.workspace_id)
        .order_by(MonitoringRule.created_at, MonitoringRule.id)
    )
    return [await body(session, r) for r in rows]


async def create(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext, payload: dict[str, Any]
) -> dict[str, Any]:
    count = await session.scalar(
        select(func.count())
        .select_from(MonitoringRule)
        .where(MonitoringRule.workspace_id == ctx.workspace_id)
    )
    if int(count or 0) >= settings.monitoring_max_rules_per_workspace:
        raise AppError(
            "This workspace has reached its monitoring-rule limit.",
            code="quota_exceeded",
            status_code=429,
        )
    if payload.get("pipeline_id") is not None:
        owned = await session.scalar(
            select(Pipeline.id).where(
                Pipeline.id == payload["pipeline_id"], Pipeline.workspace_id == ctx.workspace_id
            )
        )
        if owned is None:
            raise AppError("Pipeline not found.", code="not_found", status_code=404)
    row = MonitoringRule(
        workspace_id=ctx.workspace_id,
        pipeline_id=payload.get("pipeline_id"),
        kind=payload["kind"],
        threshold_bps=_bps(payload.get("threshold_percent")),
        column=payload.get("column"),
        min_baseline_runs=payload.get("min_baseline_runs") or 3,
        severity=payload.get("severity") or "warning",
        enabled=payload.get("enabled", True),
        created_by_user_id=ctx.user_id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await body(session, row)


async def update(
    session: AsyncSession, ctx: WorkspaceContext, rule_id: UUID, payload: dict[str, Any]
) -> dict[str, Any]:
    row = await _row(session, ctx, rule_id)
    if payload.get("threshold_percent") is not None:
        if row.kind in {"rejection_rate", "null_percentage"} and payload["threshold_percent"] > 100:
            raise AppError(
                "The threshold must be at most 100%.", code="invalid_request", status_code=422
            )
        row.threshold_bps = _bps(payload["threshold_percent"])
    for key in ("severity", "enabled", "min_baseline_runs"):
        if payload.get(key) is not None:
            setattr(row, key, payload[key])
    row.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(row)
    return await body(session, row)


async def delete(session: AsyncSession, ctx: WorkspaceContext, rule_id: UUID) -> None:
    row = await _row(session, ctx, rule_id)
    await session.delete(row)
    await session.commit()
