import asyncio
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import __version__
from tests.conftest import failing_check, override_checks, passing_check


def test_live_returns_ok(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "DataPilot AI API",
        "version": __version__,
    }


def test_ready_returns_200_when_all_dependencies_are_up(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert set(body["checks"]) == {"database", "redis"}
    for check in body["checks"].values():
        assert check["status"] == "ok"
        assert check["error"] is None
        assert check["latency_ms"] >= 0


def test_ready_returns_503_when_a_dependency_fails(app: FastAPI, client: TestClient) -> None:
    override_checks(app, {"database": failing_check, "redis": passing_check})

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == {
        "status": "error",
        "latency_ms": body["checks"]["database"]["latency_ms"],
        "error": "unavailable",
    }
    assert body["checks"]["redis"]["status"] == "ok"
    # Internal failure details stay in server logs, not in the response.
    assert "secret-host" not in response.text


def test_ready_reports_timeout_for_slow_dependency(app: FastAPI, client: TestClient) -> None:
    async def hanging_check() -> None:
        await asyncio.sleep(5)

    override_checks(app, {"database": passing_check, "redis": hanging_check})

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    redis_status = response.json()["checks"]["redis"]
    assert redis_status["error"] == "timeout"
    assert redis_status["latency_ms"] < 5000


def test_ready_runs_checks_concurrently(app: FastAPI, client: TestClient) -> None:
    async def slow_check() -> None:
        await asyncio.sleep(0.4)

    override_checks(app, {"database": slow_check, "redis": slow_check})

    started_at = time.perf_counter()
    response = client.get("/api/v1/health/ready")
    elapsed = time.perf_counter() - started_at

    assert response.status_code == 200
    # Sequential execution would take at least 0.8 s.
    assert elapsed < 0.7
