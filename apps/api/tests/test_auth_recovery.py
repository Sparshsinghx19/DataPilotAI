"""Public sign-up safeguards: email verification, password reset, enumeration resistance,
registration switch, global caps, per-address email budgets, Turnstile and production guards."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update

from app.core.errors import AppError
from app.core.turnstile import verify_turnstile
from app.models.identity import EmailToken, User
from app.services import email as mail
from tests.auth_helpers import DEFAULT_EMAIL, DEFAULT_PASSWORD
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness

API = "/api/v1"
PASSWORD = "a-brand-new-passphrase-99"
NEXT_PASSWORD = "another-fresh-passphrase-42"


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[mail.EmailMessage]:
    sent: list[mail.EmailMessage] = []

    async def capture(self: mail.EmailSender, message: mail.EmailMessage, limiter: Any) -> None:
        if not self.available:
            raise AppError("unavailable", code="email_unavailable", status_code=503)
        sent.append(message)

    monkeypatch.setattr(mail.EmailSender, "send", capture)
    return sent


def _harness(tmp_path: Path, **overrides: object) -> Iterator[Harness]:
    values: dict[str, object] = {
        "storage_dir": tmp_path / "s",
        "chroma_persist_dir": tmp_path / "c",
        "require_email_verification": True,
        "email_backend": "console",
    }
    values.update(overrides)
    yield from build_harness(make_settings(**values))


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    yield from _harness(tmp_path)


def _token(message: mail.EmailMessage) -> str:
    found = re.search(r"#token=([A-Za-z0-9_-]+)", message.text)
    assert found, message.text
    return found.group(1)


def _count(h: Harness, stmt: Any) -> int:
    async def run() -> int:
        async with h.engine.connect() as conn:
            return int((await conn.execute(stmt)).scalar_one())

    return h.run(run())  # type: ignore[no-any-return]


def _exec(h: Harness, stmt: Any) -> None:
    async def run() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(stmt)

    h.run(run())


def _register(h: Harness, email: str, password: str = PASSWORD) -> Any:
    return h.client.post(f"{API}/auth/register", json={"email": email, "password": password})


def _login(h: Harness, email: str, password: str) -> Any:
    return h.client.post(f"{API}/auth/login", json={"email": email, "password": password})


def test_options_describe_the_deployment(h: Harness) -> None:
    body = h.client.get(f"{API}/auth/options").json()
    assert body == {
        "registration_enabled": True,
        "email_verification_required": True,
        "password_reset_available": True,
        "turnstile_site_key": None,
    }


def test_signup_requires_a_confirmed_email(h: Harness, outbox: list[mail.EmailMessage]) -> None:
    h.anonymous()
    response = _register(h, "New.Person@Example.com")
    assert response.status_code == 202
    assert response.json()["verification_required"] is True
    assert response.json()["session"] is None
    assert "set-cookie" not in response.headers
    assert [m.purpose for m in outbox] == ["verify_email"]
    assert outbox[0].to == "new.person@example.com"
    assert "/verify-email#token=" in outbox[0].text  # fragment: never sent to servers

    blocked = _login(h, "new.person@example.com", PASSWORD)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "email_not_verified"
    wrong = _login(h, "new.person@example.com", "not-the-password-123")
    assert wrong.json()["error"]["code"] == "invalid_credentials"  # nothing revealed

    token = _token(outbox[0])
    assert h.client.post(f"{API}/auth/verify-email", json={"token": token}).status_code == 204
    again = h.client.post(f"{API}/auth/verify-email", json={"token": token})
    assert again.status_code == 400
    assert again.json()["error"]["code"] == "invalid_token"
    assert _login(h, "new.person@example.com", PASSWORD).status_code == 200


def test_existing_address_gets_the_same_answer(h: Harness, outbox: list[mail.EmailMessage]) -> None:
    h.anonymous()
    users_before = _count(h, select(func.count()).select_from(User))
    fresh = _register(h, "someone.else@example.com")
    taken = _register(h, DEFAULT_EMAIL.upper())
    assert taken.status_code == fresh.status_code == 202
    assert taken.json() == fresh.json()
    assert _count(h, select(func.count()).select_from(User)) == users_before + 1
    assert [m.purpose for m in outbox] == ["verify_email", "account_exists"]
    assert outbox[1].to == DEFAULT_EMAIL


def test_expired_and_superseded_tokens_are_refused(
    h: Harness, outbox: list[mail.EmailMessage]
) -> None:
    h.anonymous()
    _register(h, "late@example.com")
    first = _token(outbox[0])
    resent = h.client.post(f"{API}/auth/verify-email/resend", json={"email": "late@example.com"})
    assert resent.status_code == 202
    second = _token(outbox[1])
    superseded = h.client.post(f"{API}/auth/verify-email", json={"token": first})
    assert superseded.json()["error"]["code"] == "invalid_token"
    _exec(h, update(EmailToken).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
    expired = h.client.post(f"{API}/auth/verify-email", json={"token": second})
    assert expired.json()["error"]["code"] == "invalid_token"


def test_password_reset_flow(h: Harness, outbox: list[mail.EmailMessage]) -> None:
    other = h.client  # signed in as the default user (session to be revoked)
    assert other.get(f"{API}/auth/me").status_code == 200
    unknown = h.client.post(f"{API}/auth/password-reset", json={"email": "nobody@example.com"})
    known = h.client.post(f"{API}/auth/password-reset", json={"email": DEFAULT_EMAIL})
    assert unknown.status_code == known.status_code == 202
    assert unknown.json() == known.json()
    assert [m.purpose for m in outbox] == ["password_reset"]
    token = _token(outbox[0])

    weak = h.client.post(
        f"{API}/auth/password-reset/confirm", json={"token": token, "new_password": "short"}
    )
    assert weak.status_code == 422  # the token stays usable for a corrected password
    done = h.client.post(
        f"{API}/auth/password-reset/confirm", json={"token": token, "new_password": NEXT_PASSWORD}
    )
    assert done.status_code == 204
    reused = h.client.post(
        f"{API}/auth/password-reset/confirm", json={"token": token, "new_password": NEXT_PASSWORD}
    )
    assert reused.json()["error"]["code"] == "invalid_token"
    assert h.client.get(f"{API}/auth/me").status_code == 401  # every session revoked
    assert _login(h, DEFAULT_EMAIL, DEFAULT_PASSWORD).status_code == 401
    assert _login(h, DEFAULT_EMAIL, NEXT_PASSWORD).status_code == 200


def test_per_address_email_budget_is_silent(
    tmp_path: Path, outbox: list[mail.EmailMessage]
) -> None:
    for h in _harness(tmp_path, rate_limit_email_per_address=2):
        for _ in range(4):
            response = h.client.post(f"{API}/auth/password-reset", json={"email": DEFAULT_EMAIL})
            assert response.status_code == 202
        assert len(outbox) == 2


def test_registration_switch_and_global_cap(
    tmp_path: Path, outbox: list[mail.EmailMessage]
) -> None:
    for h in _harness(tmp_path, registration_enabled=False):
        h.anonymous()
        closed = _register(h, "a@example.com")
        assert closed.status_code == 403
        assert closed.json()["error"]["code"] == "registration_closed"
        assert h.client.get(f"{API}/auth/options").json()["registration_enabled"] is False
    for h in _harness(tmp_path / "cap", global_registrations_per_day=2):
        h.anonymous()
        assert _register(h, "b1@example.com").status_code == 202
        assert _register(h, "b2@example.com").status_code == 202
        capped = _register(h, "b3@example.com")
        assert capped.status_code == 429
        assert capped.json()["error"]["code"] == "rate_limited"


def test_recovery_is_unavailable_without_email(tmp_path: Path) -> None:
    for h in _harness(tmp_path, require_email_verification=False, email_backend="none"):
        response = h.client.post(f"{API}/auth/password-reset", json={"email": DEFAULT_EMAIL})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "email_unavailable"


# ------------------------------------------------------------------------------ Turnstile


def _turnstile_client(result: dict[str, Any] | Exception) -> httpx2.AsyncClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if isinstance(result, Exception):
            raise result
        assert b"secret=" in request.content
        return httpx2.Response(200, json=result)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def test_turnstile_fails_closed() -> None:
    asyncio.run(_turnstile_cases())


async def _turnstile_cases() -> None:
    settings = make_settings(turnstile_site_key="site", turnstile_secret_key="secret")
    with pytest.raises(AppError) as missing:
        await verify_turnstile(settings, None, "1.2.3.4")
    assert missing.value.code == "captcha_failed"
    with pytest.raises(AppError) as rejected:
        await verify_turnstile(settings, "tok", None, client=_turnstile_client({"success": False}))
    assert rejected.value.code == "captcha_failed"
    with pytest.raises(AppError) as down:
        await verify_turnstile(
            settings, "tok", None, client=_turnstile_client(httpx2.ConnectError("down"))
        )
    assert down.value.code == "captcha_unavailable"
    await verify_turnstile(settings, "tok", "1.2.3.4", client=_turnstile_client({"success": True}))
    # Not configured (local development): skipped.
    await verify_turnstile(make_settings(), None, None)


# ------------------------------------------------------------------------------ production guard

_PROD: dict[str, object] = {
    "app_env": "production",
    "log_format": "json",
    "cors_origins": ["https://app.example.com"],
    "public_app_url": "https://app.example.com",
    "postgres_password": "a-strong-database-password",
    "postgres_host": "db.example.com",
    "postgres_ssl": True,
    "redis_host": "cache.example.com",
    "redis_password": "a-strong-redis-password",
    "redis_ssl": True,
    "llm_base_url": "https://llm.example.com/v1",
    "vector_backend": "pgvector",
    "storage_backend": "s3",
    "s3_bucket": "bucket",
    "execution_sandbox": "disabled",
}


def test_production_refuses_open_registration_without_safeguards() -> None:
    with pytest.raises(ValidationError, match="REGISTRATION_ENABLED requires"):
        make_settings(**_PROD)
    make_settings(**_PROD, registration_enabled=False)
    make_settings(
        **_PROD,
        require_email_verification=True,
        email_backend="brevo",
        brevo_api_key="key",
        email_from_address="noreply@example.com",
        turnstile_site_key="site",
        turnstile_secret_key="secret",
        global_registrations_per_day=50,
        global_emails_per_day=250,
    )


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"postgres_ssl": False}, "POSTGRES_SSL"),
        ({"redis_ssl": False}, "REDIS_SSL"),
        ({"public_app_url": "http://app.example.com"}, "PUBLIC_APP_URL"),
        ({"llm_external": True}, "GLOBAL_AI_REQUESTS_PER_DAY"),
        ({"email_backend": "console"}, "EMAIL_BACKEND=console"),
    ],
)
def test_production_transport_and_budget_guards(override: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make_settings(**{**_PROD, "registration_enabled": False, **override})


# ------------------------------------------------------------------------------ proxy client IP


def test_proxy_client_ip_needs_the_shared_secret() -> None:
    from starlette.requests import Request

    from app.api.deps import client_ip

    settings = make_settings(proxy_shared_secret="proxy-secret-value-0123456789")

    def request(headers: dict[str, str]) -> Request:
        class _App:
            class state:
                pass

        _App.state.settings = settings  # type: ignore[attr-defined]
        scope = {
            "type": "http",
            "app": _App,
            "client": ("10.0.0.5", 1234),
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        }
        return Request(scope)

    forwarded = {"x-datapilot-client-ip": "203.0.113.9"}
    assert client_ip(request(forwarded)) == "10.0.0.5"  # no secret: ignored
    wrong = {**forwarded, "x-datapilot-proxy-auth": "guess"}
    assert client_ip(request(wrong)) == "10.0.0.5"
    good = {**forwarded, "x-datapilot-proxy-auth": "proxy-secret-value-0123456789"}
    assert client_ip(request(good)) == "203.0.113.9"
    junk = {
        "x-datapilot-client-ip": "not-an-ip",
        "x-datapilot-proxy-auth": "proxy-secret-value-0123456789",
    }
    assert client_ip(request(junk)) == "10.0.0.5"
