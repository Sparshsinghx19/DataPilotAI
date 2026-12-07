"""Tenant-safe operational status (docs/operations.md §Infrastructure health).

Reports availability and ages only: no hostnames, addresses, paths, versions of infrastructure
software, connection strings or raw exceptions. Worker and scheduler availability come from
durable heartbeats, not from a Redis connection.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.execution import queue, states
from app.models.execution import PipelineExecution
from app.operations import heartbeat


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _redis_ping(settings: Settings) -> bool:
    try:
        return bool(queue.redis_connection(settings).ping())
    except Exception:
        return False


async def status(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext
) -> dict[str, Any]:
    now = datetime.now(UTC)
    stale = timedelta(seconds=settings.operations_heartbeat_stale_seconds)
    started = time.perf_counter()
    try:
        await session.execute(text("SELECT 1"))
        database = {"status": "ok", "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
    except Exception:
        database = {"status": "unavailable", "latency_ms": None}
    started = time.perf_counter()
    try:
        ok = await asyncio.wait_for(asyncio.to_thread(_redis_ping, settings), timeout=3)
    except TimeoutError:
        ok = False
    queue_status = {
        "status": "ok" if ok else "unavailable",
        "latency_ms": round((time.perf_counter() - started) * 1000, 1) if ok else None,
    }

    components: dict[str, dict[str, Any]] = {}
    for kind in ("worker", "scheduler"):
        beat = await heartbeat.latest(session, kind)
        entry: dict[str, Any] = {"status": "unavailable", "last_seen_seconds": None, "details": {}}
        if beat is not None:
            age = (now - _aware(beat.last_seen_at)).total_seconds()
            entry = {
                "status": "ok" if age <= stale.total_seconds() else "unavailable",
                "last_seen_seconds": round(age),
                "details": {},
            }
            if kind == "worker":
                entry["details"] = {
                    "sandbox_ready": bool((beat.details or {}).get("sandbox_ready"))
                }
        if kind == "scheduler" and not settings.scheduling_enabled:
            entry["status"] = "disabled"
        components[kind] = entry
    runner_ready = components["worker"]["details"].get("sandbox_ready")
    runner = {
        "status": "ok"
        if runner_ready and components["worker"]["status"] == "ok"
        else "unknown"
        if components["worker"]["status"] != "ok"
        else "unavailable",
    }
    stale_before = now - timedelta(seconds=settings.execution_stale_after_seconds)
    recoverable = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(
            PipelineExecution.workspace_id == ctx.workspace_id,
            PipelineExecution.status.in_(states.CLAIMED),
            or_(
                PipelineExecution.heartbeat_at.is_(None),
                PipelineExecution.heartbeat_at < stale_before,
            ),
        )
    )
    undispatched = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(
            PipelineExecution.workspace_id == ctx.workspace_id,
            PipelineExecution.status == "queued",
            PipelineExecution.enqueued_at.is_(None),
        )
    )
    waiting_retry = await session.scalar(
        select(func.count())
        .select_from(PipelineExecution)
        .where(
            PipelineExecution.workspace_id == ctx.workspace_id,
            PipelineExecution.status == "queued",
            PipelineExecution.next_attempt_at.is_not(None),
        )
    )
    return {
        "checked_at": now,
        "database": database,
        "queue": queue_status,
        "worker": components["worker"],
        "scheduler": components["scheduler"],
        "runner": runner,
        "workspace": {
            "stale_runs": int(recoverable or 0),
            "undispatched_runs": int(undispatched or 0),
            "runs_waiting_for_retry": int(waiting_retry or 0),
        },
    }
