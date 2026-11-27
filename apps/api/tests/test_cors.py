from fastapi.testclient import TestClient

from tests.conftest import TEST_ORIGIN


def test_preflight_from_allowed_origin_is_accepted(client: TestClient) -> None:
    response = client.options(
        "/api/v1/health/ready",
        headers={"Origin": TEST_ORIGIN, "Access-Control-Request-Method": "GET"},
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == TEST_ORIGIN


def test_simple_request_exposes_request_id_header(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"Origin": TEST_ORIGIN})

    assert response.headers["access-control-allow-origin"] == TEST_ORIGIN
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()


def test_disallowed_origin_gets_no_cors_headers(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"Origin": "https://evil.example.com"})

    assert "access-control-allow-origin" not in response.headers
