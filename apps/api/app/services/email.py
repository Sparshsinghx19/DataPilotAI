"""Transactional email (verification and password reset).

Backends (``EMAIL_BACKEND``):

- ``brevo``: Brevo's transactional API over HTTPS (free plan: a daily send allowance).
- ``console``: development only (production refuses it). Logs the link so a developer can
  follow it locally; never used where real users register.
- ``none``: email unavailable; flows that need it are disabled.

Every send counts against ``GLOBAL_EMAILS_PER_DAY`` (fails closed) so a flood of requests
cannot exhaust the provider allowance or turn DataPilot into a mail relay. Message bodies
contain only fixed text and a link: no user-supplied content beyond the display name.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass

import httpx2

from app.core.config import Settings
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter, enforce
from app.core.security import fingerprint

logger = logging.getLogger(__name__)

_BREVO_URL = "https://api.brevo.com/v3/smtp/email"
_DAY = 86_400


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    text: str
    html: str
    purpose: str


def _layout(title: str, paragraphs: list[str], link: str | None, action: str | None) -> str:
    body = "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
    button = (
        f'<p><a href="{html.escape(link, quote=True)}" style="display:inline-block;'
        "padding:10px 18px;background:#4f46e5;color:#fff;border-radius:6px;"
        f'text-decoration:none">{html.escape(action)}</a></p>'
        f'<p style="color:#666;font-size:12px">Or open: {html.escape(link)}</p>'
        if link and action
        else ""
    )
    return (
        '<div style="font-family:system-ui,sans-serif;max-width:520px;color:#111">'
        f"<h2>{html.escape(title)}</h2>{body}{button}"
        '<p style="color:#666;font-size:12px">DataPilot AI. You received this because this '
        "address was entered on DataPilot. If that was not you, ignore this email.</p></div>"
    )


def verification_message(settings: Settings, to: str, token: str) -> EmailMessage:
    link = f"{settings.public_app_url.rstrip('/')}/verify-email#token={token}"
    hours = settings.email_verification_ttl_hours
    lines = [
        "Confirm your email address to finish creating your DataPilot account.",
        f"The link expires in {hours} hours and works once.",
    ]
    return EmailMessage(
        to=to,
        subject="Confirm your DataPilot email",
        text="\n\n".join([*lines, link]),
        html=_layout("Confirm your email", lines, link, "Confirm email"),
        purpose="verify_email",
    )


def reset_message(settings: Settings, to: str, token: str) -> EmailMessage:
    link = f"{settings.public_app_url.rstrip('/')}/reset-password#token={token}"
    minutes = settings.password_reset_ttl_minutes
    lines = [
        "A password reset was requested for your DataPilot account.",
        f"The link expires in {minutes} minutes and works once. Resetting signs out every session.",
    ]
    return EmailMessage(
        to=to,
        subject="Reset your DataPilot password",
        text="\n\n".join([*lines, link]),
        html=_layout("Reset your password", lines, link, "Choose a new password"),
        purpose="password_reset",
    )


def account_exists_message(settings: Settings, to: str) -> EmailMessage:
    link = f"{settings.public_app_url.rstrip('/')}/forgot-password"
    lines = [
        "Someone tried to create a DataPilot account with this address, but you already "
        "have one. Sign in instead, or reset your password if you forgot it.",
    ]
    return EmailMessage(
        to=to,
        subject="You already have a DataPilot account",
        text="\n\n".join([*lines, link]),
        html=_layout("You already have an account", lines, link, "Reset password"),
        purpose="account_exists",
    )


class EmailSender:
    def __init__(self, settings: Settings, client: httpx2.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = client

    @property
    def available(self) -> bool:
        return self._settings.email_configured

    async def send(self, message: EmailMessage, limiter: RateLimiter) -> None:
        """Send one message. Raises AppError(503) when email is unavailable or over budget."""
        settings = self._settings
        if not self.available:
            raise AppError(
                "Email is not available on this deployment.",
                code="email_unavailable",
                status_code=503,
            )
        if settings.global_emails_per_day:
            await enforce(
                limiter,
                "global:email",
                limit=settings.global_emails_per_day,
                window_seconds=_DAY,
            )
        recipient = fingerprint(message.to)[:16]
        if settings.email_backend == "console":
            # Development only (production config refuses the console backend).
            logger.info(
                "Email (console backend)",
                extra={"purpose": message.purpose, "to_fp": recipient, "text": message.text},
            )
            return
        await self._send_brevo(message, recipient)

    async def _send_brevo(self, message: EmailMessage, recipient: str) -> None:
        settings = self._settings
        assert settings.brevo_api_key is not None  # noqa: S101 - guaranteed by email_configured
        payload = {
            "sender": {"name": settings.email_from_name, "email": settings.email_from_address},
            "to": [{"email": message.to}],
            "subject": message.subject,
            "htmlContent": message.html,
            "textContent": message.text,
            "tags": [message.purpose],
        }
        client = self._client or httpx2.AsyncClient(timeout=httpx2.Timeout(10.0))
        try:
            response = await client.post(
                _BREVO_URL,
                json=payload,
                headers={
                    "api-key": settings.brevo_api_key.get_secret_value(),
                    "accept": "application/json",
                },
            )
        except httpx2.HTTPError as exc:
            logger.warning(
                "Email send failed",
                extra={"purpose": message.purpose, "error_type": type(exc).__name__},
            )
            raise _send_failed() from None
        finally:
            if self._client is None:
                await client.aclose()
        if response.status_code >= 300:
            logger.warning(
                "Email provider refused the message",
                extra={"purpose": message.purpose, "status": response.status_code},
            )
            raise _send_failed()
        logger.info("Email sent", extra={"purpose": message.purpose, "to_fp": recipient})


def _send_failed() -> AppError:
    return AppError(
        "The email could not be sent. Try again later.", code="email_send_failed", status_code=503
    )
