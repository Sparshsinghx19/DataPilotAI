"""Concurrency safety of quota reservations against real PostgreSQL (row locks).

Creates and drops its own scratch database; never touches application data. Opt in::

    DATAPILOT_INTEGRATION=1 uv run pytest -m integration
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.db.base import Base
from app.db.postgres import build_database_url, create_session_factory
from app.models.identity import User, Workspace
from app.models.knowledge import KnowledgeDocument
from app.models.usage import LLMUsageEvent
from app.services import quotas
from app.services.usage import UsageMeter

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("DATAPILOT_INTEGRATION") != "1",
        reason="set DATAPILOT_INTEGRATION=1 with PostgreSQL running",
    ),
]

CONCURRENCY = 12


async def _scratch_engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    name = f"datapilot_it_{uuid4().hex[:10]}"
    admin = create_async_engine(build_database_url(settings), isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_async_engine(
        build_database_url(settings).set(database=name), pool_size=CONCURRENCY, max_overflow=4
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()


async def _seed(engine: AsyncEngine) -> WorkspaceContext:
    sessions = create_session_factory(engine)
    user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
    workspace = Workspace(name="w", slug=uuid4().hex[:12], is_personal=True)
    async with sessions() as session:
        session.add_all([user, workspace])
        await session.commit()
    return WorkspaceContext(workspace_id=workspace.id, user_id=user.id, role="owner")


def test_concurrent_uploads_cannot_exceed_document_quota() -> None:
    settings = Settings(quota_max_documents=3, quota_max_concurrent_ingestion=100)  # type: ignore[call-arg]

    async def scenario() -> tuple[int, int, int]:
        async for engine in _scratch_engine(settings):
            ctx = await _seed(engine)
            sessions = create_session_factory(engine)

            async def attempt(i: int) -> bool:
                async with sessions() as session:
                    try:
                        await quotas.admit_upload(
                            session, settings, ctx.workspace_id, "document", 10
                        )
                        await asyncio.sleep(0.05)  # widen the race window
                        session.add(
                            KnowledgeDocument(
                                workspace_id=ctx.workspace_id,
                                name=f"d{i}",
                                original_filename=f"d{i}.md",
                                storage_key=f"ws/{ctx.workspace_id}/documents/{uuid4().hex}/original.md",
                                content_type="text/markdown",
                                file_extension="md",
                                file_size_bytes=10,
                                checksum_sha256=uuid4().hex * 2,
                                status="indexed",
                            )
                        )
                        await session.commit()
                        return True
                    except AppError as exc:
                        if exc.code != "quota_exceeded":
                            raise
                        return False

            results = await asyncio.gather(*(attempt(i) for i in range(CONCURRENCY)))
            async with sessions() as session:
                stored = await session.scalar(select(func.count()).select_from(KnowledgeDocument))
            return sum(results), CONCURRENCY - sum(results), int(stored or 0)
        raise AssertionError("unreachable")

    admitted, rejected, stored = asyncio.run(scenario())
    assert (admitted, rejected, stored) == (3, CONCURRENCY - 3, 3)


def test_concurrent_ai_reservations_cannot_exceed_daily_quota() -> None:
    settings = Settings(quota_ai_requests_per_day=4, quota_max_concurrent_ai=100)  # type: ignore[call-arg]

    async def scenario() -> tuple[int, int]:
        async for engine in _scratch_engine(settings):
            ctx = await _seed(engine)
            meter = UsageMeter(create_session_factory(engine), settings)

            async def attempt() -> bool:
                try:
                    await meter.reserve(ctx, operation="test", provider="p", model="m")
                    return True
                except AppError as exc:
                    if exc.code != "quota_exceeded":
                        raise
                    return False

            results = await asyncio.gather(*(attempt() for _ in range(CONCURRENCY)))
            async with create_session_factory(engine)() as session:
                rows = await session.scalar(select(func.count()).select_from(LLMUsageEvent))
            return sum(results), int(rows or 0)
        raise AssertionError("unreachable")

    assert asyncio.run(scenario()) == (4, 4)


def test_concurrent_ai_calls_limit() -> None:
    settings = Settings(quota_max_concurrent_ai=2)  # type: ignore[call-arg]

    async def scenario() -> int:
        async for engine in _scratch_engine(settings):
            ctx = await _seed(engine)
            meter = UsageMeter(create_session_factory(engine), settings)

            async def attempt() -> bool:
                try:
                    await meter.reserve(ctx, operation="test", provider="p", model="m")
                    return True
                except AppError as exc:
                    if exc.code != "too_many_concurrent_operations":
                        raise
                    return False

            return sum(await asyncio.gather(*(attempt() for _ in range(CONCURRENCY))))
        raise AssertionError("unreachable")

    assert asyncio.run(scenario()) == 2


def test_redis_rate_limiter_concurrency_expiry_and_outage() -> None:
    from app.core.rate_limit import RedisRateLimiter
    from app.db.redis import create_redis_client

    settings = Settings()  # type: ignore[call-arg]

    async def scenario() -> None:
        redis = create_redis_client(settings)
        limiter = RedisRateLimiter(redis)
        key = f"it:{uuid4().hex}"
        try:
            # 50 concurrent hits against a limit of 10: INCR is atomic, so exactly 10 pass.
            results = await asyncio.gather(
                *(limiter.hit(key, limit=10, window_seconds=2) for _ in range(50))
            )
            assert sum(r is None for r in results) == 10
            assert all(r is not None and r >= 1 for r in results if r is not None)
            # Every counter key carries a TTL: windows expire on their own.
            ttls = [await redis.ttl(k) async for k in redis.scan_iter(f"rl:{key}:*")]
            assert ttls
            assert all(0 < t <= 3 for t in ttls)
            await asyncio.sleep(2.1)
            assert await limiter.hit(key, limit=10, window_seconds=2) is None
        finally:
            await redis.aclose()

        broken = create_redis_client(settings.model_copy(update={"redis_port": 1}))
        try:
            with pytest.raises(ConnectionError):
                await RedisRateLimiter(broken).hit(key, limit=1, window_seconds=1)
        finally:
            await broken.aclose()

    asyncio.run(scenario())
