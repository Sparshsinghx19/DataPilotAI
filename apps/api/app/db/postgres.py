"""PostgreSQL engine factory.

The API uses SQLAlchemy 2.x in async mode with the ``asyncpg`` driver. ORM models,
sessions, and Alembic migrations are introduced with the first persisted entity
(Milestone 1); Milestone 0 only needs the engine for readiness checks.
"""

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


def create_db_engine(settings: Settings) -> AsyncEngine:
    """Create the engine. No connection is opened until first use."""
    return create_async_engine(
        build_database_url(settings),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        connect_args={"timeout": settings.health_check_timeout_seconds},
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
