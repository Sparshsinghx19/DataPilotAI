"""Scheduler process (docs/operations.md §Scheduler). Run:
``uv run python -m app.operations.scheduler``.

A separate process from the API and the worker. It needs PostgreSQL and Redis (through the M6
dispatch), never Docker. Each tick:

1. **materialize** — for every active schedule whose ``next_run_at`` is due (row-locked with
   ``SKIP LOCKED`` so concurrent schedulers split the work), record the due occurrence(s) and
   advance ``next_run_at`` in one transaction. ``(schedule_id, scheduled_for)`` is unique, so two
   schedulers can never record the same occurrence twice. Occurrences later than the misfire
   grace are recorded as *missed* (bounded), and the misfire policy decides whether the latest
   one still runs. There is never a catch-up burst.
2. **submit** — claim pending occurrences with a lease (crash recovery: an unfinished claim is
   retried after the lease) and submit each through ``schedules.submit``, which re-checks the
   approval, membership, overlap and quotas, then calls the M6 execution service with the
   idempotency key ``schedule-occurrence:<id>``. ``pipeline_executions.occurrence_id`` is unique:
   at most one run per occurrence, whatever Redis does.
3. **monitor** — evaluate finished runs for alerts, warn about expiring approvals, detect a
   missing worker, apply retention (``app.operations.monitor``).

PostgreSQL holds all state; restarting the scheduler loses nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import socket
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.object_storage import ObjectStorage, create_object_storage
from app.models.operations import PipelineSchedule, PipelineScheduleOccurrence
from app.operations import heartbeat, monitor, schedules
from app.operations.schedule_calc import occurrences

logger = logging.getLogger(__name__)
INSTANCE = heartbeat.instance_id("scheduler", f"{socket.gethostname()}-{os.getpid()}")
_BATCH = 50


@dataclass
class Context:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    storage: ObjectStorage
    instance: str = INSTANCE


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


async def materialize(ctx: Context, schedule_id: UUID, now: datetime) -> list[UUID]:
    """Record the due occurrences of one schedule and advance it. Returns pending ids."""
    settings = ctx.settings
    async with ctx.sessions() as session:
        row = await session.scalar(
            select(PipelineSchedule)
            .where(PipelineSchedule.id == schedule_id)
            .with_for_update(skip_locked=True)
        )
        if row is None or row.state != "active" or row.next_run_at is None:
            return []
        first = _aware(row.next_run_at)
        if first > now:
            return []
        timing = schedules.timing_of(row)
        cap = settings.schedule_max_missed_recorded + 1
        # Walk forward to ``now`` keeping only the latest ``cap`` due times (bounded memory and
        # work even after long downtime; the rest are only counted).
        due_tail: deque[datetime] = deque([first], maxlen=cap)
        total = 1
        cursor = first
        for _ in range(200):
            batch = occurrences(timing, after=cursor, count=1000, until=now)
            if not batch:
                break
            due_tail.extend(batch)
            total += len(batch)
            cursor = batch[-1]
        due = list(due_tail)
        grace = timedelta(seconds=settings.schedule_misfire_grace_seconds)
        on_time = [t for t in due if now - t <= grace]
        run_at: datetime | None = None
        if on_time:
            run_at = on_time[-1]
        elif row.misfire_policy == "run_latest":
            run_at = due[-1]
        missed = [t for t in due if t != run_at]
        recorded_missed = missed[-(cap - 1) :] if missed else []
        unrecorded = (total - (1 if run_at else 0)) - len(recorded_missed)
        pending: list[PipelineScheduleOccurrence] = []
        for at in recorded_missed:
            late = run_at is not None and at < run_at and now - at <= grace
            reason = (
                "Superseded by a later occurrence that was also due."
                if late
                else f"Not run: due at {at.isoformat()}, more than "
                f"{settings.schedule_misfire_grace_seconds}s late (misfire policy: "
                f"{row.misfire_policy})."
            )
            if at == recorded_missed[0] and unrecorded:
                reason += f" {unrecorded} earlier occurrence(s) were also missed."
            session.add(
                PipelineScheduleOccurrence(
                    workspace_id=row.workspace_id,
                    schedule_id=row.id,
                    scheduled_for=at,
                    trigger="scheduled",
                    schedule_revision=row.revision,
                    approval_id=row.approval_id,
                    status="missed",
                    reason_code="misfire" if not late else "superseded",
                    reason=reason,
                    attempts=0,
                    resolved_at=now,
                )
            )
        if run_at is not None:
            occ = PipelineScheduleOccurrence(
                workspace_id=row.workspace_id,
                schedule_id=row.id,
                scheduled_for=run_at,
                trigger="scheduled",
                schedule_revision=row.revision,
                approval_id=row.approval_id,
                status="pending",
                reason_code=None if now - run_at <= grace else "run_late",
                attempts=0,
            )
            session.add(occ)
            pending.append(occ)
        nxt = occurrences(timing, after=now, count=1)
        row.next_run_at = nxt[0] if nxt else None
        row.last_run_at = due[-1]
        if row.next_run_at is None:
            row.state = "completed"
            row.state_code = None
            row.state_reason = "No further occurrences."
        try:
            await session.commit()
        except IntegrityError:
            # Already recorded (another scheduler won the race). Still move the schedule past
            # these due times so it never retries them forever.
            await session.rollback()
            logger.info("occurrence already recorded", extra={"schedule_id": str(schedule_id)})
            await _advance(ctx, schedule_id, due[-1], now)
            return []
        logger.info(
            "schedule occurrences recorded",
            extra={
                "schedule_id": str(row.id),
                "workspace_id": str(row.workspace_id),
                "event_type": "occurrences_recorded",
                "due": total,
                "missed": total - (1 if run_at else 0),
            },
        )
        return [o.id for o in pending]


async def _advance(ctx: Context, schedule_id: UUID, last_due: datetime, now: datetime) -> None:
    async with ctx.sessions() as session:
        row = await session.scalar(
            select(PipelineSchedule)
            .where(PipelineSchedule.id == schedule_id)
            .with_for_update(skip_locked=True)
        )
        if row is None or row.state != "active":
            return
        if row.next_run_at is not None and _aware(row.next_run_at) > now:
            return  # the winner already advanced it
        nxt = occurrences(schedules.timing_of(row), after=max(now, last_due), count=1)
        row.next_run_at = nxt[0] if nxt else None
        previous = _aware(row.last_run_at) if row.last_run_at else last_due
        row.last_run_at = max(previous, last_due)
        if row.next_run_at is None:
            row.state = "completed"
        await session.commit()


async def tick(ctx: Context, now: datetime | None = None) -> dict[str, int]:
    """One scheduler iteration (also used by tests)."""
    now = now or datetime.now(UTC)
    counts: dict[str, Any] = {"occurrences": 0, "submitted": 0, "blocked": 0, "skipped": 0}
    async with ctx.sessions() as session:
        await heartbeat.beat(
            session, ctx.instance, "scheduler", {"poll": ctx.settings.scheduler_poll_seconds}
        )
        due = list(
            await session.scalars(
                select(PipelineSchedule.id)
                .where(PipelineSchedule.state == "active", PipelineSchedule.next_run_at <= now)
                .order_by(PipelineSchedule.next_run_at)
                .limit(_BATCH)
            )
        )
    for schedule_id in due:
        counts["occurrences"] += len(await materialize(ctx, schedule_id, now))
    lease = datetime.now(UTC) - timedelta(seconds=ctx.settings.schedule_claim_lease_seconds)
    async with ctx.sessions() as session:
        pending = list(
            await session.scalars(
                select(PipelineScheduleOccurrence.id)
                .where(
                    PipelineScheduleOccurrence.status == "pending",
                    or_(
                        PipelineScheduleOccurrence.claimed_at.is_(None),
                        PipelineScheduleOccurrence.claimed_at < lease,
                    ),
                )
                .order_by(PipelineScheduleOccurrence.scheduled_for)
                .limit(_BATCH)
            )
        )
    for occurrence_id in pending:
        async with ctx.sessions() as session:
            try:
                status = await schedules.claim_and_submit(
                    session, ctx.storage, ctx.settings, occurrence_id, ctx.instance
                )
            except Exception:
                logger.exception(
                    "occurrence submission failed; retried after the lease",
                    extra={"occurrence_id": str(occurrence_id)},
                )
                continue
        if status in counts:
            counts[status] += 1
    counts.update(await monitor.sweep(ctx.sessions, ctx.settings))
    return counts


def _context(settings: Settings) -> tuple[Context, Any]:
    from app.db.postgres import create_db_engine, create_session_factory

    engine = create_db_engine(settings)
    return (
        Context(
            settings=settings,
            sessions=create_session_factory(engine),
            storage=create_object_storage(settings),
        ),
        engine,
    )


async def run(settings: Settings, *, once: bool = False) -> None:
    ctx, engine = _context(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows has no loop signal handlers: KeyboardInterrupt stops it there.
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    logger.info("scheduler starting", extra={"instance": ctx.instance})
    try:
        while not stop.is_set():
            try:
                counts = await tick(ctx)
                if any(counts.values()):
                    logger.info("scheduler tick", extra=counts)
            except Exception:
                logger.exception("scheduler tick failed; retrying next poll")
            if once:
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.scheduler_poll_seconds)
    finally:
        await engine.dispose()
        logger.info("scheduler stopped", extra={"instance": ctx.instance})


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - process entry point
    from app.core.logging import configure_logging

    parser = argparse.ArgumentParser(description="DataPilot scheduler and operations monitor")
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(settings, once=args.once))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
