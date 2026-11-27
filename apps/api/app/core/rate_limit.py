"""Fixed-window rate limiting on Redis.

Auth endpoints fail **closed** when Redis is unavailable (a brute-force window must never open
because a dependency is down). Callers choose via ``fail_open``.
"""

from __future__ import annotations

import logging
import time
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import AppError

logger = logging.getLogger(__name__)


class RateLimiter(Protocol):
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        """Count one hit. Returns seconds to wait if over the limit, else ``None``.

        Raises ``ConnectionError`` when the backend is unavailable.
        """
        ...


class RedisRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        window = int(time.time() // window_seconds)
        redis_key = f"rl:{key}:{window}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(redis_key)
                pipe.expire(redis_key, window_seconds + 1)
                count, _ = await pipe.execute()
        except (RedisError, OSError) as exc:
            raise ConnectionError("rate limiter unavailable") from exc
        if int(count) > limit:
            return max(1, int((window + 1) * window_seconds - time.time()))
        return None


class InMemoryRateLimiter:
    """Single-process limiter for tests and tooling (not for multi-replica deployments)."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self.unavailable = False

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        if self.unavailable:
            raise ConnectionError("rate limiter unavailable")
        window = int(time.time() // window_seconds)
        bucket = f"{key}:{window}"
        self._counts[bucket] = self._counts.get(bucket, 0) + 1
        if self._counts[bucket] > limit:
            return max(1, int((window + 1) * window_seconds - time.time()))
        return None


async def enforce(
    limiter: RateLimiter,
    key: str,
    *,
    limit: int,
    window_seconds: int,
    fail_open: bool = False,
) -> None:
    try:
        retry_after = await limiter.hit(key, limit=limit, window_seconds=window_seconds)
    except ConnectionError:
        # Never silent: every degraded decision is logged (alert on this message).
        logger.warning(
            "Rate limiter unavailable", extra={"fail_open": fail_open, "bucket": key.split(":")[0]}
        )
        if fail_open:
            return
        raise AppError(
            "This service is temporarily unavailable. Try again shortly.",
            code="rate_limiter_unavailable",
            status_code=503,
        ) from None
    if retry_after is not None:
        raise AppError(
            f"Too many requests. Try again in {retry_after} seconds.",
            code="rate_limited",
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
