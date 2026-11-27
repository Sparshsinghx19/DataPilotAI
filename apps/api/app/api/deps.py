"""Shared FastAPI dependencies. Override these in tests via ``app.dependency_overrides``."""

import logging
from collections.abc import AsyncIterator
from functools import partial
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.db.postgres import ping_database
from app.db.redis import ping_redis
from app.knowledge.runtime import KnowledgeRuntime
from app.services.health import DependencyCheck

logger = logging.getLogger(__name__)


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_readiness_checks(request: Request) -> dict[str, DependencyCheck]:
    state = request.app.state
    return {
        "database": partial(ping_database, state.db_engine),
        "redis": partial(ping_redis, state.redis),
    }


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped async database session.

    Commits on clean exit, rolls back on exception, and always closes the session.
    """
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with session_factory() as session:
        try:
            # Connect eagerly so an unreachable database becomes a clean 503 instead of an
            # arbitrary driver exception deep inside a service.
            await session.connection()
        except (OSError, TimeoutError, OperationalError, InterfaceError) as exc:
            logger.error("Database unavailable", extra={"error_type": type(exc).__name__})
            raise AppError(
                "The database is unavailable. Try again shortly.",
                code="database_unavailable",
                status_code=503,
            ) from None
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
ReadinessChecksDep = Annotated[dict[str, DependencyCheck], Depends(get_readiness_checks)]
DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]


# --- Knowledge Assistant (Milestone 2) ---------------------------------------------------

CLIENT_HEADER = "X-DataPilot-Client"


def require_client_header(request: Request) -> None:
    """Cross-site request guard for state-changing knowledge endpoints.

    There is no authentication yet. A custom header forces a CORS preflight, so a page on
    another origin cannot submit uploads or questions through the user's browser (simple
    ``multipart/form-data`` POSTs would otherwise bypass CORS entirely).
    """
    if request.headers.get(CLIENT_HEADER) != "web":
        raise AppError(
            f"Missing required {CLIENT_HEADER} header.",
            code="client_header_required",
            status_code=403,
        )


def get_knowledge_runtime(request: Request) -> KnowledgeRuntime:
    runtime: KnowledgeRuntime | None = getattr(request.app.state, "knowledge", None)
    if runtime is None:
        raise AppError(
            "The knowledge service is not initialised.",
            code="knowledge_unavailable",
            status_code=503,
        )
    return runtime


KnowledgeRuntimeDep = Annotated[KnowledgeRuntime, Depends(get_knowledge_runtime)]
ClientHeaderGuard = Depends(require_client_header)
