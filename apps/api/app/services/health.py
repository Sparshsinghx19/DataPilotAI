"""Readiness evaluation: run dependency checks concurrently, each bounded by a timeout."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping

from app.schemas.health import DependencyStatus, ReadinessResponse

DependencyCheck = Callable[[], Awaitable[None]]
"""An async callable that returns normally when the dependency is usable and raises otherwise."""

logger = logging.getLogger(__name__)


async def _run_check(name: str, check: DependencyCheck, timeout_s: float) -> DependencyStatus:
    started_at = time.perf_counter()

    def elapsed_ms() -> float:
        return round((time.perf_counter() - started_at) * 1000, 2)

    try:
        async with asyncio.timeout(timeout_s):
            await check()
    except TimeoutError:
        logger.warning("Readiness check timed out", extra={"check": name, "timeout_s": timeout_s})
        return DependencyStatus(status="error", latency_ms=elapsed_ms(), error="timeout")
    except Exception as exc:
        # Log the cause server-side; the response only exposes a coarse reason.
        logger.warning(
            "Readiness check failed",
            extra={"check": name, "error_type": type(exc).__name__, "error": str(exc)},
        )
        return DependencyStatus(status="error", latency_ms=elapsed_ms(), error="unavailable")
    return DependencyStatus(status="ok", latency_ms=elapsed_ms())


async def evaluate_readiness(
    checks: Mapping[str, DependencyCheck], timeout_s: float
) -> ReadinessResponse:
    names = list(checks)
    results = await asyncio.gather(*(_run_check(name, checks[name], timeout_s) for name in names))
    statuses = dict(zip(names, results, strict=True))
    ready = all(status.status == "ok" for status in statuses.values())
    return ReadinessResponse(status="ready" if ready else "not_ready", checks=statuses)
