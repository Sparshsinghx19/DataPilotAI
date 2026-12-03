"""Application factory.

Run locally with::

    uv run uvicorn app.main:create_app --factory --reload

A factory (rather than a module-level ``app``) keeps configuration validation out of
import time, so tests can build apps with explicit settings.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app import __version__
from app.api.deps import IDEMPOTENCY_HEADER, WORKSPACE_HEADER
from app.api.knowledge_errors import register_knowledge_exception_handlers
from app.api.v1.router import api_router
from app.core.body_limit import BodyLimitRule, BodySizeLimitMiddleware
from app.core.config import Settings, get_settings
from app.core.csrf import CLIENT_HEADER, CSRFMiddleware
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.core.rate_limit import RedisRateLimiter
from app.db.postgres import create_db_engine, create_session_factory
from app.db.redis import create_redis_client
from app.knowledge.ingestion import reconcile_on_startup, sweep_orphan_files
from app.knowledge.runtime import KnowledgeRuntime, build_knowledge_runtime

logger = logging.getLogger(__name__)

EngineFactory = Callable[[Settings], AsyncEngine]
KnowledgeFactory = Callable[[Settings, async_sessionmaker[AsyncSession]], KnowledgeRuntime]

# Multipart framing overhead allowed on top of the document size limit.
_MULTIPART_OVERHEAD_BYTES = 1024 * 1024
_JSON_BODY_LIMIT_BYTES = 256 * 1024
_AUTH_BODY_LIMIT_BYTES = 16 * 1024


async def _reconcile_knowledge(
    runtime: KnowledgeRuntime, factory: async_sessionmaker[AsyncSession]
) -> None:
    """Best effort: a database outage at startup must not prevent the API from starting."""
    from app.services.documents import finish_pending_deletions

    try:
        pending = await reconcile_on_startup(factory)
        if pending:
            async with factory() as session:
                await finish_pending_deletions(session, runtime, pending)
        await sweep_orphan_files(factory, runtime.storage)
    except Exception as exc:
        logger.warning(
            "Knowledge startup reconciliation skipped", extra={"error_type": type(exc).__name__}
        )


def create_app(
    settings: Settings | None = None,
    *,
    engine_factory: EngineFactory | None = None,
    knowledge_factory: KnowledgeFactory | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db_engine = (engine_factory or create_db_engine)(settings)
        app.state.session_factory = create_session_factory(app.state.db_engine)
        app.state.redis = create_redis_client(settings)
        app.state.rate_limiter = RedisRateLimiter(app.state.redis)
        # Components load lazily (model on first use), so startup stays fast and never
        # fails because the embedding model, ChromaDB or the LLM is unavailable.
        app.state.knowledge = (knowledge_factory or build_knowledge_runtime)(
            settings, app.state.session_factory
        )
        await _reconcile_knowledge(app.state.knowledge, app.state.session_factory)
        # Warm the vector store (first Chroma open is slow) without delaying startup.
        warmup = asyncio.create_task(app.state.knowledge.probe_vector_store(60.0))
        logger.info(
            "Application started",
            extra={"environment": settings.app_env, "version": __version__},
        )
        try:
            yield
        finally:
            warmup.cancel()
            await app.state.knowledge.aclose()
            await app.state.redis.aclose()
            await app.state.db_engine.dispose()
            logger.info("Application stopped")

    # Interactive API docs are disabled in production.
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.state.settings = settings

    register_exception_handlers(app)
    register_knowledge_exception_handlers(app)

    # Middleware added last runs outermost:
    #   CORS → RequestContext (request id, 500 fallback) → CSRF/Origin → BodySizeLimit → routes.
    prefix = settings.api_v1_prefix
    app.add_middleware(
        BodySizeLimitMiddleware,
        rules=[
            BodyLimitRule(
                f"{prefix}/documents", settings.document_max_bytes + _MULTIPART_OVERHEAD_BYTES
            ),
            BodyLimitRule(
                f"{prefix}/datasets", settings.dataset_max_bytes + _MULTIPART_OVERHEAD_BYTES
            ),
            BodyLimitRule(f"{prefix}/knowledge", _JSON_BODY_LIMIT_BYTES),
            BodyLimitRule(f"{prefix}/pipelines", _JSON_BODY_LIMIT_BYTES),
            BodyLimitRule(f"{prefix}/auth", _AUTH_BODY_LIMIT_BYTES),
        ],
    )
    app.add_middleware(CSRFMiddleware, allowed_origins=settings.cors_origins)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        # Session cookie; origins are an explicit allowlist (wildcards rejected by Settings).
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        # Exactly the headers the web client sends. Idempotency-Key: POST /executions (M6).
        allow_headers=[
            "Content-Type",
            REQUEST_ID_HEADER,
            CLIENT_HEADER,
            WORKSPACE_HEADER,
            IDEMPOTENCY_HEADER,
        ],
        # Content-Disposition: the web client reads the download file name (artifacts, outputs).
        expose_headers=[REQUEST_ID_HEADER, "Content-Disposition"],
        max_age=600,
    )

    app.include_router(api_router, prefix=prefix)
    return app
