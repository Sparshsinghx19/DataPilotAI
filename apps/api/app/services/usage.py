"""LLM usage metering (Milestone 2.5C), reusable by any AI feature (M3 planning, generation).

Wrap a provider per request::

    llm = MeteredLLM(runtime.llm, UsageMeter(sessions, settings), ctx, operation="knowledge_query")

Each ``complete()`` call:
1. reserves a ``pending`` usage row under the workspace lock (daily request quota, monthly
   token quota incl. a reservation of ``LLM_MAX_TOKENS``, concurrent-call limit) and commits;
2. calls the wrapped provider and measures wall-clock inference time;
3. completes the row as ``succeeded`` (tokens as reported by the provider, or ``unavailable``
   when it reported none) or ``failed`` (stable error code), releasing the reservation.

Usage is recorded in its own short transactions, independent of the request's session, so a
failed request still leaves an accurate record. Nothing is estimated for accounting.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.knowledge.types import ChatRequest, ChatResult, KnowledgeError, LLMProvider
from app.models.usage import LLMUsageEvent
from app.services import quotas

logger = logging.getLogger(__name__)


def provider_name(llm: LLMProvider) -> str:
    return str(getattr(llm, "provider_name", "openai_compatible"))


class UsageMeter:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self._sessions = sessions
        self._settings = settings

    async def reserve(
        self,
        ctx: WorkspaceContext,
        *,
        operation: str,
        provider: str,
        model: str,
        reserve_tokens: int | None = None,
    ) -> UUID:
        """Hold quota for one call. ``reserve_tokens`` defaults to ``LLM_MAX_TOKENS``; callers
        pass the request's own ``max_tokens`` so larger structured outputs are covered."""
        reserve_tokens = reserve_tokens or self._settings.llm_max_tokens
        async with self._sessions() as session:
            await quotas.admit_ai_request(
                session, self._settings, ctx.workspace_id, reserve_tokens=reserve_tokens
            )
            event = LLMUsageEvent(
                workspace_id=ctx.workspace_id,
                user_id=ctx.user_id,
                operation=operation,
                provider=provider,
                model=model,
                status="pending",
                reserved_tokens=reserve_tokens,
            )
            session.add(event)
            await session.commit()
            return event.id

    async def complete(
        self,
        event_id: UUID,
        *,
        result: ChatResult | None,
        error_code: str | None,
        duration_ms: float,
    ) -> None:
        values: dict[str, object] = {
            "status": "succeeded" if result is not None else "failed",
            "error_code": error_code,
            "reserved_tokens": 0,
            "duration_ms": round(duration_ms, 1),
            "completed_at": datetime.now(UTC),
        }
        if result is not None:
            values["model"] = result.model or "unknown"
            values["prompt_tokens"] = result.prompt_tokens
            values["completion_tokens"] = result.completion_tokens
            reported = result.prompt_tokens is not None or result.completion_tokens is not None
            values["token_source"] = "reported" if reported else "unavailable"
        else:
            values["token_source"] = "unavailable"  # noqa: S105
        try:
            async with self._sessions() as session:
                await session.execute(
                    update(LLMUsageEvent).where(LLMUsageEvent.id == event_id).values(**values)
                )
                await session.commit()
        except Exception as exc:
            # Never fail the user's request over bookkeeping; the pending row expires.
            logger.error(
                "Usage record could not be completed",
                extra={"event_id": str(event_id), "error_type": type(exc).__name__},
            )


class MeteredLLM:
    """``LLMProvider`` decorator that enforces AI quotas and records usage per call."""

    def __init__(
        self,
        inner: LLMProvider,
        meter: UsageMeter,
        ctx: WorkspaceContext,
        *,
        operation: str,
    ) -> None:
        self._inner = inner
        self._meter = meter
        self._ctx = ctx
        self._operation = operation

    @property
    def model(self) -> str:
        return self._inner.model

    async def health_check(self) -> None:
        await self._inner.health_check()

    async def complete(self, request: ChatRequest) -> ChatResult:
        event_id = await self._meter.reserve(
            self._ctx,
            operation=self._operation,
            provider=provider_name(self._inner),
            model=self._inner.model,
            reserve_tokens=request.max_tokens,
        )
        started = time.perf_counter()
        try:
            result = await self._inner.complete(request)
        except BaseException as exc:  # includes cancellation: release the reservation
            code = exc.code if isinstance(exc, KnowledgeError) else type(exc).__name__[:64]
            await self._meter.complete(
                event_id,
                result=None,
                error_code=code,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise
        await self._meter.complete(
            event_id,
            result=result,
            error_code=None,
            duration_ms=(time.perf_counter() - started) * 1000,
        )
        return result
