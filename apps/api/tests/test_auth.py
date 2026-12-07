"""Authentication, session lifecycle, CSRF/Origin guard, rate limits and settings validation."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.security import hash_token
from app.models.identity import AuthSession, User, WorkspaceMember
from tests.auth_helpers import DEFAULT_EMAIL, DEFAULT_PASSWORD, DEFAULT_WORKSPACE_ID
from tests.conftest import TEST_ORIGIN, make_settings
from tests.knowledge.conftest import Harness, build_harness

API = "/api/v1"
NEW_PASSWORD = "a-brand-new-passphrase-99"


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    settings = make_settings(storage_dir=tmp_path / "s", chroma_persist_dir=tmp_path / "c")
    yield from build_harness(settings)


def _rows(h: Harness, stmt: Any) -> list[Any]:
    async def run() -> list[Any]:
        async with h.engine.connect() as conn:
            return list((await conn.execute(stmt)).all())

    return h.run(run())  # type: ignore[no-any-return]


def _exec(h: Harness, stmt: Any) -> None:
    async def run() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(stmt)

    h.run(run())


# ------------------------------------------------------------------------------ registration


def test_register_creates_user_personal_workspace_and_session(h: Harness) -> None:
    h.anonymous()
    response = h.client.post(
        f"{API}/auth/register",
        json={"email": "  New.User@Example.COM ", "password": NEW_PASSWORD, "display_name": "Ann"},
    )
    assert response.status_code == 201
    assert response.json()["verification_required"] is False
    body = response.json()["session"]
    assert body["user"]["email"] == "new.user@example.com"
    assert body["user"]["display_name"] == "Ann"
    assert len(body["workspaces"]) == 1
    workspace = body["workspaces"][0]
    assert workspace["role"] == "owner"
    assert workspace["is_personal"] is True
    assert body["default_workspace_id"] == workspace["id"]
    assert "password" not in response.text
    assert response.headers["cache-control"] == "no-store"

    cookie = response.headers["set-cookie"]
    assert cookie.startswith("dp_session=")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert "Secure" not in cookie  # test env; production is covered below

    me = h.client.get(f"{API}/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["id"] == body["user"]["id"]

    # Stored credentials: argon2id hash and a SHA-256 token hash, never raw values.
    token = h.client.cookies.get("dp_session")
    assert token
    user_row = _rows(h, select(User.password_hash).where(User.email == "new.user@example.com"))
    assert user_row[0][0].startswith("$argon2id$")
    sessions = _rows(h, select(AuthSession.token_hash))
    assert (hash_token(token),) in sessions
    assert all(token not in row[0] for row in sessions)


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"email": "not-an-email", "password": NEW_PASSWORD}, "invalid_email"),
        ({"email": "a@b.co", "password": "short"}, "weak_password"),
        ({"email": "a@b.co", "password": "password1234"}, "weak_password"),
        ({"email": "longname@b.co", "password": "longname"}, "weak_password"),
        ({"email": "a@b.co", "password": "x" * 129}, "validation_error"),
        ({"email": "a@b.co"}, "validation_error"),
    ],
)
def test_register_rejects_invalid_input(h: Harness, payload: dict[str, str], code: str) -> None:
    h.anonymous()
    response = h.client.post(f"{API}/auth/register", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert NEW_PASSWORD not in response.text
    assert "set-cookie" not in response.headers


def test_register_duplicate_email_conflicts(h: Harness) -> None:
    h.anonymous()
    response = h.client.post(
        f"{API}/auth/register", json={"email": DEFAULT_EMAIL.upper(), "password": NEW_PASSWORD}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


# ------------------------------------------------------------------------------ login/logout


@pytest.mark.parametrize(
    ("email", "password"),
    [(DEFAULT_EMAIL, "wrong-password-123"), ("nobody@example.com", DEFAULT_PASSWORD), ("x", "y")],
)
def test_login_failures_are_generic(h: Harness, email: str, password: str) -> None:
    h.anonymous()
    response = h.client.post(f"{API}/auth/login", json={"email": email, "password": password})
    assert response.status_code == 401
    error = response.json()["error"]
    assert error["code"] == "invalid_credentials"
    assert error["message"] == "Invalid email or password."
    assert "set-cookie" not in response.headers


def test_login_rotates_session_and_logout_revokes_server_side(h: Harness) -> None:
    old_token = h.tokens[DEFAULT_EMAIL]
    response = h.client.post(
        f"{API}/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 200
    new_token = h.client.cookies.get("dp_session")
    assert new_token
    assert new_token != old_token

    # The session presented with the login was revoked (fixation defence).
    h.client.cookies.clear()
    h.client.cookies.set("dp_session", old_token)
    assert h.client.get(f"{API}/auth/me").status_code == 401

    h.client.cookies.clear()
    h.client.cookies.set("dp_session", new_token)
    assert h.client.get(f"{API}/auth/me").status_code == 200
    logout = h.client.post(f"{API}/auth/logout")
    assert logout.status_code == 204
    assert (
        'dp_session=""' in logout.headers["set-cookie"]
        or "Max-Age=0" in logout.headers["set-cookie"]
    )
    # Replaying the token after logout fails: revocation is server-side, not cookie-only.
    h.client.cookies.clear()
    h.client.cookies.set("dp_session", new_token)
    assert h.client.get(f"{API}/auth/me").status_code == 401
    # Logout without a session is a harmless no-op.
    h.anonymous()
    assert h.client.post(f"{API}/auth/logout").status_code == 204


def test_logout_all_revokes_every_session(h: Harness) -> None:
    first = h.tokens[DEFAULT_EMAIL]
    h.anonymous()
    h.client.post(f"{API}/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD})
    second = h.client.cookies.get("dp_session")
    assert h.client.post(f"{API}/auth/logout-all").status_code == 204
    for token in (first, second):
        h.client.cookies.clear()
        h.client.cookies.set("dp_session", token or "")
        assert h.client.get(f"{API}/auth/me").status_code == 401


@pytest.mark.parametrize("field", ["expires_at", "last_seen_at", "revoked_at"])
def test_expired_idle_or_revoked_sessions_are_rejected(h: Harness, field: str) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=400)
    _exec(h, update(AuthSession).values({field: long_ago}))
    response = h.client.get(f"{API}/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_disabled_user_cannot_use_session_or_log_in(h: Harness) -> None:
    _exec(h, update(User).values(disabled_at=datetime.now(UTC)))
    assert h.client.get(f"{API}/auth/me").status_code == 401
    h.anonymous()
    response = h.client.post(
        f"{API}/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 401


@pytest.mark.parametrize("token", ["", "garbage", "x" * 300])
def test_forged_tokens_are_rejected(h: Harness, token: str) -> None:
    h.client.cookies.clear()
    h.client.cookies.set("dp_session", token)
    assert h.client.get(f"{API}/auth/me").status_code == 401


# ------------------------------------------------------------------------------ account


def test_profile_update_and_password_change(h: Harness) -> None:
    patched = h.client.patch(f"{API}/auth/me", json={"display_name": "  Owner\x00  Name "})
    assert patched.status_code == 200
    assert patched.json()["user"]["display_name"] == "Owner Name"

    wrong = h.client.post(
        f"{API}/auth/password",
        json={"current_password": "not-the-password", "new_password": NEW_PASSWORD},
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "invalid_current_password"

    weak = h.client.post(
        f"{API}/auth/password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": "short"},
    )
    assert weak.status_code == 422

    old_token = h.client.cookies.get("dp_session")
    changed = h.client.post(
        f"{API}/auth/password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert changed.status_code == 204
    assert h.client.get(f"{API}/auth/me").status_code == 200  # fresh cookie issued
    h.client.cookies.clear()
    h.client.cookies.set("dp_session", old_token or "")
    assert h.client.get(f"{API}/auth/me").status_code == 401  # every old session revoked

    h.anonymous()
    old = h.client.post(
        f"{API}/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert old.status_code == 401
    new = h.client.post(
        f"{API}/auth/login", json={"email": DEFAULT_EMAIL, "password": NEW_PASSWORD}
    )
    assert new.status_code == 200


# ------------------------------------------------------------------------------ authorization

PROTECTED = [
    ("GET", "/auth/me"),
    ("PATCH", "/auth/me"),
    ("POST", "/auth/logout-all"),
    ("POST", "/auth/password"),
    ("GET", "/datasets"),
    ("POST", "/datasets"),
    ("GET", "/datasets/00000000-0000-4000-8000-000000000001"),
    ("GET", "/datasets/00000000-0000-4000-8000-000000000001/schema"),
    ("GET", "/datasets/00000000-0000-4000-8000-000000000001/quality"),
    ("GET", "/datasets/00000000-0000-4000-8000-000000000001/preview"),
    ("GET", "/documents"),
    ("POST", "/documents"),
    ("GET", "/documents/00000000-0000-4000-8000-000000000001"),
    ("DELETE", "/documents/00000000-0000-4000-8000-000000000001"),
    ("POST", "/documents/00000000-0000-4000-8000-000000000001/reindex"),
    ("POST", "/knowledge/query"),
    ("GET", "/knowledge/status"),
    ("GET", "/knowledge/conversations"),
    ("POST", "/knowledge/conversations"),
    ("GET", "/knowledge/conversations/00000000-0000-4000-8000-000000000001"),
    ("GET", "/knowledge/conversations/00000000-0000-4000-8000-000000000001/messages"),
    ("DELETE", "/knowledge/conversations/00000000-0000-4000-8000-000000000001"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_non_public_endpoints_require_authentication(h: Harness, method: str, path: str) -> None:
    h.anonymous()
    response = h.client.request(method, f"{API}{path}")
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "unauthenticated"


def test_every_registered_route_is_covered_by_the_auth_matrix(h: Harness) -> None:
    public = {
        ("GET", "/health/live"),
        ("GET", "/health/ready"),
        ("POST", "/auth/register"),
        ("POST", "/auth/login"),
        ("POST", "/auth/logout"),
    }
    covered = {(m, p.replace("00000000-0000-4000-8000-000000000001", "{id}")) for m, p in PROTECTED}
    app = h.client.app
    for route in app.routes:  # type: ignore[attr-defined]
        path = getattr(route, "path", "")
        if not path.startswith(API):
            continue
        normalized = path[len(API) :]
        for name in ("{dataset_id}", "{document_id}", "{conversation_id}"):
            normalized = normalized.replace(name, "{id}")
        for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}:
            assert (method, normalized) in public | covered, (method, normalized)


def test_workspace_header_requires_membership(h: Harness) -> None:
    other = "00000000-0000-4000-8000-0000000000ff"
    for value in (other, "not-a-uuid"):
        response = h.client.get(f"{API}/documents", headers={"X-Workspace-Id": value})
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "workspace_not_found"
    ok = h.client.get(f"{API}/documents", headers={"X-Workspace-Id": str(DEFAULT_WORKSPACE_ID)})
    assert ok.status_code == 200


def test_viewer_role_is_read_only(h: Harness) -> None:
    _exec(h, update(WorkspaceMember).values(role="viewer"))
    assert h.client.get(f"{API}/documents").status_code == 200
    upload = h.upload("doc.md", b"# Title\n\nSome content for the viewer test.")
    assert upload.status_code == 403
    assert upload.json()["error"]["code"] == "forbidden"
    csv = h.client.post(f"{API}/datasets", files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")})
    assert csv.status_code == 403


# ------------------------------------------------------------------------------ CSRF / Origin


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/datasets"),
        ("POST", "/documents"),
        ("POST", "/knowledge/query"),
        ("POST", "/auth/login"),
        ("POST", "/auth/logout"),
        ("DELETE", "/documents/00000000-0000-4000-8000-000000000001"),
        ("PATCH", "/auth/me"),
    ],
)
def test_unsafe_requests_need_client_header(h: Harness, method: str, path: str) -> None:
    response = h.client.request(method, f"{API}{path}", headers={"X-DataPilot-Client": "nope"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "client_header_required"


def test_unsafe_requests_from_foreign_origin_are_rejected(h: Harness) -> None:
    response = h.client.post(
        f"{API}/knowledge/conversations", headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "origin_not_allowed"
    allowed = h.client.post(f"{API}/knowledge/conversations", headers={"Origin": TEST_ORIGIN})
    assert allowed.status_code == 201


def test_safe_methods_skip_the_csrf_guard(h: Harness) -> None:
    response = h.client.get(f"{API}/documents", headers={"X-DataPilot-Client": "nope"})
    assert response.status_code == 200


def test_cors_allows_credentials_for_allowlisted_origin_only(h: Harness) -> None:
    preflight = h.client.options(
        f"{API}/documents",
        headers={
            "Origin": TEST_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-datapilot-client,x-workspace-id",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == TEST_ORIGIN
    assert preflight.headers["access-control-allow-credentials"] == "true"
    denied = h.client.options(
        f"{API}/documents",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in denied.headers


# ------------------------------------------------------------------------------ rate limits


def test_login_rate_limit_returns_429_with_retry_after(h: Harness) -> None:
    h.anonymous()
    body = {"email": "victim@example.com", "password": "wrong-password-1"}
    statuses = [h.client.post(f"{API}/auth/login", json=body).status_code for _ in range(6)]
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429
    limited = h.client.post(f"{API}/auth/login", json=body)
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1


def test_register_rate_limit_per_ip(h: Harness) -> None:
    h.anonymous()
    codes = [
        h.client.post(
            f"{API}/auth/register", json={"email": f"u{i}@example.com", "password": NEW_PASSWORD}
        ).status_code
        for i in range(6)
    ]
    assert codes == [201] * 5 + [429]


def test_auth_rate_limiter_fails_closed(h: Harness) -> None:
    h.client.app.state.rate_limiter.unavailable = True  # type: ignore[attr-defined]
    response = h.client.post(
        f"{API}/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rate_limiter_unavailable"


# ------------------------------------------------------------------------------ settings


def test_production_cookie_is_secure_and_host_prefixed() -> None:
    settings = make_settings().model_copy(update={"app_env": "production"})
    assert settings.cookie_secure is True
    assert settings.session_cookie_name == "__Host-dp_session"


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"cors_origins": ["http://app.example.com"]}, "CORS_ORIGINS"),
        ({"session_cookie_secure": False}, "SESSION_COOKIE_SECURE"),
        ({"log_format": "console"}, "LOG_FORMAT"),
        ({"llm_base_url": None}, "LLM_BASE_URL"),
        ({"llm_base_url": "http://llm.internal/v1"}, "LLM_BASE_URL"),
        ({}, "VECTOR_BACKEND"),
        ({}, "STORAGE_BACKEND"),
    ],
)
def test_production_validator_refuses_insecure_config(
    overrides: dict[str, object], problem: str
) -> None:
    values: dict[str, object] = {
        "app_env": "production",
        "cors_origins": ["https://app.example.com"],
        "log_format": "json",
        "llm_base_url": "https://llm.example.com/v1",
    }
    values.update(overrides)
    with pytest.raises(ValueError, match=problem):
        Settings(_env_file=None, postgres_password="x", **values)  # type: ignore[arg-type]


def test_session_lifetime_settings_are_consistent() -> None:
    with pytest.raises(ValueError, match="SESSION_IDLE_DAYS"):
        make_settings(session_idle_days=40, session_absolute_days=30)


def test_password_hash_is_argon2id() -> None:
    from app.core.security import hash_password, verify_password

    digest = hash_password(NEW_PASSWORD)
    assert digest.startswith("$argon2id$")  # argon2id, not argon2i/argon2d
    assert verify_password(digest, NEW_PASSWORD)
    assert not verify_password(digest, NEW_PASSWORD + "x")
    assert not verify_password(None, NEW_PASSWORD)
    assert not verify_password("not-a-hash", NEW_PASSWORD)
