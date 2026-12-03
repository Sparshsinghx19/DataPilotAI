from typing import Any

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


# Exactly what the browser sends before "Run pipeline" (apps/web/src/lib/api/executions.ts:
# startExecution -> apiRequest): JSON body, CSRF client header, workspace and idempotency key.
# Accept is CORS-safelisted, so browsers leave it out of Access-Control-Request-Headers.
RUN_PREFLIGHT_HEADERS = "content-type,idempotency-key,x-datapilot-client,x-workspace-id"


def _preflight(client: TestClient, origin: str, headers: str = RUN_PREFLIGHT_HEADERS) -> Any:
    return client.options(
        "/api/v1/executions",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": headers,
        },
    )


def test_execution_run_preflight_is_accepted_for_an_allowed_origin(client: TestClient) -> None:
    response = _preflight(client, TEST_ORIGIN)

    assert response.status_code == 200, response.text
    h = response.headers
    assert h["access-control-allow-origin"] == TEST_ORIGIN
    assert h["access-control-allow-credentials"] == "true"
    allowed = {x.strip().lower() for x in h["access-control-allow-headers"].split(",")}
    assert set(RUN_PREFLIGHT_HEADERS.split(",")) <= allowed
    assert "POST" in h["access-control-allow-methods"]


def test_execution_run_preflight_is_denied_for_another_origin(client: TestClient) -> None:
    response = _preflight(client, "https://evil.example.com")

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_preflight_still_rejects_headers_the_client_never_sends(client: TestClient) -> None:
    response = _preflight(client, TEST_ORIGIN, RUN_PREFLIGHT_HEADERS + ",x-forwarded-user")

    assert response.status_code == 400


def test_download_file_name_is_readable_cross_origin(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"Origin": TEST_ORIGIN})

    exposed = response.headers["access-control-expose-headers"].lower()
    assert "content-disposition" in exposed
