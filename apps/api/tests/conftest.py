"""Shared fixtures.

Unit tests never touch real PostgreSQL or Redis: readiness checks are replaced through
``app.dependency_overrides``. Tests marked ``integration`` exercise real services.
"""

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_readiness_checks
from app.core.config import Settings
from app.main import create_app
from app.services.health import DependencyCheck

TEST_ORIGIN = "http://localhost:3000"


def make_settings(**overrides: object) -> Settings:
    """Build settings without reading the developer's .env file."""
    values: dict[str, object] = {
        "app_env": "test",
        "log_format": "console",
        "postgres_password": "test-password",
        "cors_origins": [TEST_ORIGIN],
        "health_check_timeout_seconds": 0.5,
        # Unit tests never need Docker: generated code runs in the process sandbox.
        "execution_sandbox": "process",
        # Never write test uploads or indexes into the repository's storage/ directory.
        "storage_dir": Path(tempfile.mkdtemp(prefix="datapilot-test-")),
        "chroma_persist_dir": Path(tempfile.mkdtemp(prefix="datapilot-test-chroma-")),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


async def passing_check() -> None:
    return None


async def failing_check() -> None:
    raise ConnectionRefusedError("connection refused (secret-host:5432)")


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    application = create_app(settings)
    application.dependency_overrides[get_readiness_checks] = lambda: {
        "database": passing_check,
        "redis": passing_check,
    }
    return application


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def override_checks(app: FastAPI, checks: dict[str, DependencyCheck]) -> None:
    app.dependency_overrides[get_readiness_checks] = lambda: checks


@pytest.fixture(autouse=True)
def _offline_knowledge_runtime(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep every app built in tests offline: no model loading, no ChromaDB files, no LLM.

    Tests that exercise real components pass ``knowledge_factory`` explicitly; tests that
    need startup reconciliation against their own database use ``@pytest.mark.reconcile``.
    """
    import app.main as main_module
    from app.knowledge.runtime import build_knowledge_runtime
    from tests.knowledge.fakes import HashingEmbeddings, InMemoryVectorStore

    def _fake_runtime(settings: Settings, session_factory: object) -> object:
        return build_knowledge_runtime(
            settings,
            session_factory,  # type: ignore[arg-type]
            embeddings=HashingEmbeddings(),
            vector_store=InMemoryVectorStore(),
            use_configured_llm=False,
            inline_ingestion=True,
        )

    monkeypatch.setattr(main_module, "build_knowledge_runtime", _fake_runtime)
    # No Redis in unit tests: auth rate limits use an in-process counter.
    from app.core.rate_limit import InMemoryRateLimiter

    monkeypatch.setattr(main_module, "RedisRateLimiter", lambda _redis: InMemoryRateLimiter())
    if request.node.get_closest_marker("reconcile") is None:

        async def _no_reconcile(*_: object) -> list[object]:
            return []

        monkeypatch.setattr(main_module, "reconcile_on_startup", _no_reconcile)
