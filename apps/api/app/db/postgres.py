"""PostgreSQL engine factory.

The API uses SQLAlchemy 2.x in async mode with the ``asyncpg`` driver. ORM models,
sessions, and Alembic migrations are introduced with the first persisted entity
(Milestone 1); Milestone 0 only needs the engine for readiness checks.
"""

import ssl
from typing import Any

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def build_database_url(settings: Settings) -> URL:
    """Build the connection URL. ``str(url)`` masks the password, so it is safe to log."""
    return URL.create(
        drivername="postgresql+asyncpg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def database_connect_args(settings: Settings) -> dict[str, Any]:
    """asyncpg arguments. With POSTGRES_SSL the server certificate and host name are verified."""
    args: dict[str, Any] = {"timeout": settings.health_check_timeout_seconds}
    if settings.postgres_ssl:
        args["ssl"] = ssl.create_default_context()
    return args


def sync_conninfo(settings: Settings) -> dict[str, Any]:
    """libpq keyword arguments for synchronous clients (the pgvector store).

    With POSTGRES_SSL the server certificate is verified against the system trust store.
    """
    info: dict[str, Any] = {
        "host": settings.postgres_host,
        "port": settings.postgres_port,
        "user": settings.postgres_user,
        "password": settings.postgres_password.get_secret_value(),
        "dbname": settings.postgres_db,
    }
    if settings.postgres_ssl:
        info.update(sslmode="verify-full", sslrootcert="system")
    return info


def create_db_engine(settings: Settings) -> AsyncEngine:
    """Create the engine. No connection is opened until first use."""
    return create_async_engine(
        build_database_url(settings),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        connect_args=database_connect_args(settings),
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory bound to the provided engine."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )


async def ping_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
