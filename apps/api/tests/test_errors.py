"""Error envelope, request ID propagation, and last-resort 500 handling."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient

from app.core.errors import AppError
from tests.conftest import make_settings


@pytest.fixture
def app_with_test_routes() -> FastAPI:
    from app.main import create_app

    app = create_app(make_settings())

    @app.get("/test/boom")
    async def boom() -> None:
        raise RuntimeError("database password is hunter2")

    @app.get("/test/app-error")
    async def app_error() -> None:
        raise AppError("Dataset is locked.", code="dataset_locked", status_code=409)

    @app.get("/test/items")
    async def items(limit: int = Query(ge=1, le=100)) -> dict[str, int]:
        return {"limit": limit}

    return app


@pytest.fixture
def test_client(app_with_test_routes: FastAPI) -> Iterator[TestClient]:
    with TestClient(app_with_test_routes, raise_server_exceptions=False) as client:
        yield client


def test_unknown_route_returns_not_found_envelope(test_client: TestClient) -> None:
    response = test_client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["message"] == "Not Found"
    assert error["request_id"] == response.headers["x-request-id"]
    assert error["details"] == []


def test_method_not_allowed_uses_envelope(test_client: TestClient) -> None:
    response = test_client.post("/api/v1/health/live", headers={"X-DataPilot-Client": "web"})

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_validation_error_lists_fields_without_echoing_input(test_client: TestClient) -> None:
    response = test_client.get("/test/items", params={"limit": "999999"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"][0]["field"] == "query.limit"
    assert error["details"][0]["type"] == "less_than_equal"
    assert "999999" not in response.text


def test_app_error_uses_its_status_and_code(test_client: TestClient) -> None:
    response = test_client.get("/test/app-error")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "dataset_locked"
    assert response.json()["error"]["message"] == "Dataset is locked."


def test_unhandled_exception_returns_generic_500(test_client: TestClient) -> None:
    response = test_client.get("/test/boom")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["message"] == "An unexpected error occurred."
    assert error["request_id"] == response.headers["x-request-id"]
    assert "hunter2" not in response.text
    assert "RuntimeError" not in response.text


def test_request_id_is_generated_when_absent(test_client: TestClient) -> None:
    response = test_client.get("/api/v1/health/live")

    request_id = response.headers["x-request-id"]
    assert len(request_id) == 32


def test_valid_incoming_request_id_is_propagated(test_client: TestClient) -> None:
    response = test_client.get("/api/v1/health/live", headers={"X-Request-ID": "trace-abc.123"})

    assert response.headers["x-request-id"] == "trace-abc.123"


def test_malformed_incoming_request_id_is_replaced(test_client: TestClient) -> None:
    response = test_client.get(
        "/api/v1/health/live", headers={"X-Request-ID": "bad id\twith<script>"}
    )

    assert response.headers["x-request-id"] != "bad id\twith<script>"
    assert len(response.headers["x-request-id"]) == 32
