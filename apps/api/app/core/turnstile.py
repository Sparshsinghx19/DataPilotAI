"""Cloudflare Turnstile verification (bot protection for sign-up and account recovery).

Fails closed: a missing token, a provider error or a timeout rejects the request. When Turnstile
is not configured (local development), verification is skipped; production refuses to enable
registration without it.
"""

from __future__ import annotations

import logging

import httpx2

from app.core.config import Settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def _rejected() -> AppError:
    return AppError(
        "Verification failed. Complete the check and try again.",
        code="captcha_failed",
        status_code=400,
    )


async def verify_turnstile(
    settings: Settings,
    token: str | None,
    remote_ip: str | None,
    *,
    client: httpx2.AsyncClient | None = None,
) -> None:
    if not settings.turnstile_configured:
        return
    if not token or len(token) > 2048:
        raise _rejected()
    assert settings.turnstile_secret_key is not None  # noqa: S101 - turnstile_configured
    data = {"secret": settings.turnstile_secret_key.get_secret_value(), "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    owned = client is None
    http = client or httpx2.AsyncClient(timeout=httpx2.Timeout(8.0))
    try:
        response = await http.post(_VERIFY_URL, data=data)
        result = response.json() if response.status_code == 200 else {}
    except (httpx2.HTTPError, ValueError) as exc:
        logger.warning("Turnstile verification failed", extra={"error_type": type(exc).__name__})
        raise AppError(
            "Verification is temporarily unavailable. Try again shortly.",
            code="captcha_unavailable",
            status_code=503,
        ) from None
    finally:
        if owned:
            await http.aclose()
    if result.get("success") is not True:
        logger.info("Turnstile rejected", extra={"codes": result.get("error-codes", [])[:3]})
        raise _rejected()
