"""Readiness against real PostgreSQL and Redis.

Opt in after ``docker compose up -d``::

    DATAPILOT_INTEGRATION=1 uv run pytest -m integration

Uses the real settings (environment + repository-root ``.env``).
"""

import os

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("DATAPILOT_INTEGRATION") != "1",
        reason="set DATAPILOT_INTEGRATION=1 with PostgreSQL and Redis running",
    ),
]


def test_ready_against_real_services() -> None:
    settings = Settings()  # type: ignore[call-arg]

    with TestClient(create_app(settings)) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "ok"
