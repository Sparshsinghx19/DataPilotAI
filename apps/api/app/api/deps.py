"""Shared FastAPI dependencies. Override these in tests via ``app.dependency_overrides``."""

import hmac
import ipaddress
import logging
from collections.abc import AsyncIterator
from functools import partial
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.context import Principal, WorkspaceContext
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter, enforce
from app.db.object_storage import ObjectStorage
from app.db.postgres import ping_database
from app.db.redis import ping_redis
from app.knowledge.runtime import KnowledgeRuntime
from app.models.identity import User
from app.services import auth as auth_service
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


# --- Authentication & workspaces (Milestone 2.5) -----------------------------------------

WORKSPACE_HEADER = "X-Workspace-Id"
IDEMPOTENCY_HEADER = "Idempotency-Key"  # POST /executions; also allowed by CORS (main.py)


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


def _ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def client_ip(request: Request) -> str:
    """Client address for rate limiting.

    ``X-Forwarded-For`` is honoured only when the socket peer is a configured trusted proxy
    (``TRUSTED_PROXIES``); the client is then the right-most address that is not itself a
    trusted proxy. Anything a client writes into the header to the left of that is ignored, so
    spoofed headers cannot pick another identity. Do not also enable uvicorn --proxy-headers.
    """
    peer = request.client.host if request.client else "unknown"
    settings: Settings = request.app.state.settings
    if settings.proxy_shared_secret is not None:
        # The web app's same-origin proxy (Vercel) authenticates itself with a shared secret
        # and forwards the address it saw. Without the exact secret the header is ignored.
        presented = request.headers.get("x-datapilot-proxy-auth", "")
        forwarded_ip = request.headers.get("x-datapilot-client-ip", "").strip()
        if (
            presented
            and hmac.compare_digest(
                presented.encode(), settings.proxy_shared_secret.get_secret_value().encode()
            )
            and _ip(forwarded_ip) is not None
        ):
            return forwarded_ip
    if not settings.trusted_proxies:
        return peer
    networks = [ipaddress.ip_network(n, strict=False) for n in settings.trusted_proxies]

    def trusted(addr: str) -> bool:
        ip = _ip(addr)
        return ip is not None and any(ip in net for net in networks)

    if not trusted(peer):
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    for hop in reversed([h for h in forwarded.split(",") if h.strip()]):
        if _ip(hop) is None:
            break  # malformed chain: stop at the last trustworthy hop
        if not trusted(hop):
            return hop.strip()
    return peer


async def get_current_session(
    request: Request, session: DbSessionDep, settings: SettingsDep
) -> tuple[Principal, User]:
    resolved = await auth_service.resolve_session(
        session, settings, request.cookies.get(settings.session_cookie_name)
    )
    if resolved is None:
        raise AppError("Authentication required.", code="unauthenticated", status_code=401)
    # General per-user API limit. Reads degrade open (logged) when Redis is down so the app
    # stays usable; state-changing requests fail closed.
    await enforce(
        request.app.state.rate_limiter,
        f"api:user:{resolved[0].user_id}",
        limit=settings.rate_limit_api_per_user,
        window_seconds=settings.rate_limit_api_window_seconds,
        fail_open=request.method in {"GET", "HEAD", "OPTIONS"},
    )
    return resolved


CurrentSessionDep = Annotated[tuple[Principal, User], Depends(get_current_session)]


async def get_principal(current: CurrentSessionDep) -> Principal:
    return current[0]


PrincipalDep = Annotated[Principal, Depends(get_principal)]


async def get_workspace(
    request: Request, principal: PrincipalDep, session: DbSessionDep
) -> WorkspaceContext:
    """Resolve the active workspace from ``X-Workspace-Id`` (default: personal workspace).

    The header is untrusted: membership is always checked; non-members get 404.
    """
    raw = request.headers.get(WORKSPACE_HEADER)
    workspace_id: UUID | None = None
    if raw:
        try:
            workspace_id = UUID(raw)
        except ValueError:
            raise AppError(
                "Workspace not found.", code="workspace_not_found", status_code=404
            ) from None
    return await auth_service.resolve_workspace(session, principal, workspace_id)


WorkspaceDep = Annotated[WorkspaceContext, Depends(get_workspace)]


async def get_writable_workspace(ctx: WorkspaceDep) -> WorkspaceContext:
    if not ctx.can_write:
        raise AppError(
            "Your role in this workspace is read-only.", code="forbidden", status_code=403
        )
    return ctx


WritableWorkspaceDep = Annotated[WorkspaceContext, Depends(get_writable_workspace)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]

RateBucket = Literal["upload", "ai", "reindex", "execute"]


def rate_limit(bucket: RateBucket) -> Any:
    """Per-user limit for an expensive operation; fails closed when Redis is unavailable.
    Settings: ``RATE_LIMIT_<BUCKET>_PER_USER`` / ``RATE_LIMIT_<BUCKET>_WINDOW_SECONDS``."""

    async def dependency(
        principal: PrincipalDep, settings: SettingsDep, limiter: RateLimiterDep
    ) -> None:
        await enforce(
            limiter,
            f"{bucket}:user:{principal.user_id}",
            limit=getattr(settings, f"rate_limit_{bucket}_per_user"),
            window_seconds=getattr(settings, f"rate_limit_{bucket}_window_seconds"),
        )

    return Depends(dependency)


# --- Knowledge Assistant (Milestone 2) ---------------------------------------------------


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


def get_object_storage(runtime: KnowledgeRuntimeDep) -> ObjectStorage:
    """The single configured storage backend (shared by documents and datasets)."""
    return runtime.storage.objects


ObjectStorageDep = Annotated[ObjectStorage, Depends(get_object_storage)]
