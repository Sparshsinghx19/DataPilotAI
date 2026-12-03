"""Durable liveness records for background processes (scheduler, workers).

Instance ids are opaque digests: no hostnames, paths or process details are stored where tenant
views read them. Health is derived from ``last_seen_at``, never from a Redis connection alone.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.operations import ServiceHeartbeat


def instance_id(kind: str, raw: str) -> str:
    return f"{kind}-{hashlib.sha256(raw.encode()).hexdigest()[:16]}"


async def beat(
    session: AsyncSession, instance: str, kind: str, details: dict[str, Any] | None = None
) -> None:
    now = datetime.now(UTC)
    row = await session.get(ServiceHeartbeat, instance)
    if row is None:
        session.add(
            ServiceHeartbeat(
                instance_id=instance,
                kind=kind,
                started_at=now,
                last_seen_at=now,
                details=details or {},
            )
        )
    else:
        row.last_seen_at = now
        row.details = details or {}
    # Forget instances that stopped long ago (bounded table).
    await session.execute(
        delete(ServiceHeartbeat).where(ServiceHeartbeat.last_seen_at < now - timedelta(days=1))
    )
    await session.commit()


async def latest(session: AsyncSession, kind: str) -> ServiceHeartbeat | None:
    return await session.scalar(
        select(ServiceHeartbeat)
        .where(ServiceHeartbeat.kind == kind)
        .order_by(ServiceHeartbeat.last_seen_at.desc())
        .limit(1)
    )
