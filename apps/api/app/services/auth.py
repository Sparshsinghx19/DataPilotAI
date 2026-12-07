"""Authentication, sessions and workspace membership.

Framework-agnostic: routes translate cookies/headers into calls here. Error messages are
generic where specificity would reveal whether an account exists (login).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import Principal, WorkspaceContext
from app.core.errors import AppError
from app.core.security import (
    COMMON_PASSWORDS,
    fingerprint,
    hash_password,
    hash_token,
    new_session_token,
    password_needs_rehash,
    verify_password,
)
from app.models.identity import AuthSession, EmailToken, User, Workspace, WorkspaceMember
from app.schemas.auth import SessionResponse, UserResponse, WorkspaceResponse

logger = logging.getLogger(__name__)

# Pragmatic syntax check (deliverability is proven by email verification, P1).
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
# last_seen_at is written at most this often per session (avoids a write per request).
_TOUCH_INTERVAL = timedelta(minutes=5)
_INVALID_CREDENTIALS = "Invalid email or password."


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    # SQLite (unit tests) returns naive datetimes; PostgreSQL returns aware ones.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def normalize_email(email: str) -> str:
    cleaned = unicodedata.normalize("NFKC", email).strip().lower()
    if len(cleaned) > 254 or not _EMAIL_RE.fullmatch(cleaned):
        raise AppError("Enter a valid email address.", code="invalid_email", status_code=422)
    return cleaned


def validate_password(password: str, *, email: str, settings: Settings) -> None:
    if len(password) < settings.password_min_length:
        raise AppError(
            f"Password must be at least {settings.password_min_length} characters.",
            code="weak_password",
            status_code=422,
        )
    if len(password) > 128:
        raise AppError(
            "Password must be at most 128 characters.", code="weak_password", status_code=422
        )
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS or lowered == email or lowered == email.split("@")[0]:
        raise AppError(
            "This password is too common or too easy to guess.",
            code="weak_password",
            status_code=422,
        )


def _clean_display_name(value: str | None) -> str | None:
    if value is None:
        return None
    printable = "".join(ch for ch in unicodedata.normalize("NFC", value) if ch.isprintable())
    cleaned = " ".join(printable.split())[:120]
    return cleaned or None


# --------------------------------------------------------------------------------------------
# Registration and login
# --------------------------------------------------------------------------------------------


async def register_user(
    session: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    display_name: str | None,
) -> User:
    """Create the user, a personal workspace and an owner membership in one transaction."""
    normalized = normalize_email(email)
    validate_password(password, email=normalized, settings=settings)
    if await session.scalar(select(User.id).where(User.email == normalized)) is not None:
        raise _email_taken()

    user = User(
        email=normalized,
        display_name=_clean_display_name(display_name),
        password_hash=hash_password(password),
    )
    workspace = Workspace(
        name=f"{user.display_name or normalized.split('@')[0]}'s workspace"[:120],
        slug=f"u-{user.id.hex[:16]}",
        is_personal=True,
    )
    session.add_all([user, workspace])
    await session.flush()
    session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner"))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise _email_taken() from None
    logger.info("User registered", extra={"user_id": str(user.id)})
    return user


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
    """Active user for an address, or None (invalid syntax, unknown or disabled)."""
    try:
        normalized = normalize_email(email)
    except AppError:
        return None
    user = await session.scalar(select(User).where(User.email == normalized))
    return user if user is not None and user.disabled_at is None else None


def _email_taken() -> AppError:
    return AppError(
        "An account with this email already exists.", code="email_taken", status_code=409
    )


async def authenticate(session: AsyncSession, *, email: str, password: str) -> User:
    try:
        normalized = normalize_email(email)
    except AppError:
        verify_password(None, password)  # same work as a real attempt
        raise AppError(_INVALID_CREDENTIALS, code="invalid_credentials", status_code=401) from None
    user = await session.scalar(select(User).where(User.email == normalized))
    ok = verify_password(user.password_hash if user else None, password)
    if user is None or not ok or user.disabled_at is not None:
        logger.info("Login failed", extra={"email_fp": fingerprint(normalized)[:16]})
        raise AppError(_INVALID_CREDENTIALS, code="invalid_credentials", status_code=401)
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    return user


# --------------------------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------------------------


async def create_session(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    ip: str | None,
    user_agent: str | None,
) -> str:
    """Persist a new session and return the raw token (only its hash is stored)."""
    token = new_session_token()
    now = _now()
    session.add(
        AuthSession(
            user_id=user.id,
            token_hash=hash_token(token),
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(days=settings.session_absolute_days),
            ip_hash=fingerprint(ip) if ip else None,
            user_agent=(user_agent or "")[:255] or None,
        )
    )
    await session.commit()
    return token


async def resolve_session(
    session: AsyncSession, settings: Settings, token: str | None
) -> tuple[Principal, User] | None:
    if not token or len(token) > 256:
        return None
    row = await session.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .where(AuthSession.token_hash == hash_token(token))
    )
    found = row.first()
    if found is None:
        return None
    auth_session, user = found
    now = _now()
    idle_deadline = _aware(auth_session.last_seen_at) + timedelta(days=settings.session_idle_days)
    if (
        auth_session.revoked_at is not None
        or user.disabled_at is not None
        or _aware(auth_session.expires_at) <= now
        or idle_deadline <= now
    ):
        return None
    if now - _aware(auth_session.last_seen_at) > _TOUCH_INTERVAL:
        auth_session.last_seen_at = now
        await session.commit()
    return Principal(user_id=user.id, session_id=auth_session.id), user


async def revoke_session(session: AsyncSession, session_id: UUID) -> None:
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    await session.commit()


async def revoke_session_token(session: AsyncSession, token: str | None) -> None:
    if not token or len(token) > 256:
        return
    await session.execute(
        update(AuthSession)
        .where(AuthSession.token_hash == hash_token(token), AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    await session.commit()


async def revoke_all_sessions(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    await session.commit()


# --------------------------------------------------------------------------------------------
# Workspaces
# --------------------------------------------------------------------------------------------


async def list_memberships(session: AsyncSession, user_id: UUID) -> list[WorkspaceResponse]:
    rows = await session.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(Workspace.is_personal.desc(), WorkspaceMember.created_at, Workspace.id)
    )
    return [
        WorkspaceResponse(
            id=ws.id, name=ws.name, slug=ws.slug, role=role, is_personal=ws.is_personal
        )
        for ws, role in rows.all()
    ]


async def resolve_workspace(
    session: AsyncSession, principal: Principal, workspace_id: UUID | None
) -> WorkspaceContext:
    """Membership check. A workspace the user does not belong to is reported as not found."""
    query = select(WorkspaceMember.workspace_id, WorkspaceMember.role).where(
        WorkspaceMember.user_id == principal.user_id
    )
    if workspace_id is not None:
        query = query.where(WorkspaceMember.workspace_id == workspace_id)
    else:
        query = (
            query.join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
            .order_by(Workspace.is_personal.desc(), WorkspaceMember.created_at)
            .limit(1)
        )
    found = (await session.execute(query)).first()
    if found is None:
        raise AppError("Workspace not found.", code="workspace_not_found", status_code=404)
    return WorkspaceContext(workspace_id=found[0], user_id=principal.user_id, role=found[1])


async def session_response(session: AsyncSession, user: User) -> SessionResponse:
    workspaces = await list_memberships(session, user.id)
    return SessionResponse(
        user=UserResponse(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            created_at=user.created_at,
        ),
        workspaces=workspaces,
        default_workspace_id=workspaces[0].id if workspaces else None,
    )


# --------------------------------------------------------------------------------------------
# Account management
# --------------------------------------------------------------------------------------------


async def update_profile(session: AsyncSession, user: User, *, display_name: str | None) -> User:
    user.display_name = _clean_display_name(display_name)
    await session.commit()
    return user


async def change_password(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    current_password: str,
    new_password: str,
) -> None:
    """Verify, re-hash, and revoke every session (the caller issues a fresh one)."""
    if not verify_password(user.password_hash, current_password):
        raise AppError(
            "The current password is incorrect.", code="invalid_current_password", status_code=400
        )
    validate_password(new_password, email=user.email, settings=settings)
    user.password_hash = hash_password(new_password)
    await session.flush()
    await revoke_all_sessions(session, user.id)
    logger.info("Password changed", extra={"user_id": str(user.id)})


# --------------------------------------------------------------------------------------------
# Email verification and password reset (single-use, hashed, expiring tokens)
# --------------------------------------------------------------------------------------------

_TOKEN_TTL = {
    "verify_email": lambda s: timedelta(hours=s.email_verification_ttl_hours),
    "password_reset": lambda s: timedelta(minutes=s.password_reset_ttl_minutes),
}


def _invalid_token() -> AppError:
    return AppError(
        "This link is invalid or has expired. Request a new one.",
        code="invalid_token",
        status_code=400,
    )


async def issue_email_token(
    session: AsyncSession, settings: Settings, user: User, purpose: str
) -> str:
    """Create a token for ``purpose``; earlier unused tokens of that purpose stop working."""
    now = _now()
    await session.execute(
        update(EmailToken)
        .where(
            EmailToken.user_id == user.id,
            EmailToken.purpose == purpose,
            EmailToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    token = new_session_token()
    session.add(
        EmailToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(token),
            expires_at=now + _TOKEN_TTL[purpose](settings),
            created_at=now,
        )
    )
    await session.commit()
    return token


async def _consume_email_token(session: AsyncSession, raw: str, purpose: str) -> User:
    if not raw or len(raw) > 256:
        raise _invalid_token()
    found = (
        await session.execute(
            select(EmailToken, User)
            .join(User, User.id == EmailToken.user_id)
            .where(EmailToken.token_hash == hash_token(raw), EmailToken.purpose == purpose)
        )
    ).first()
    if found is None:
        raise _invalid_token()
    token, user = found
    if (
        token.used_at is not None
        or _aware(token.expires_at) <= _now()
        or user.disabled_at is not None
    ):
        raise _invalid_token()
    # Conditional update: of two concurrent uses, exactly one succeeds.
    claimed = await session.execute(
        update(EmailToken)
        .where(EmailToken.id == token.id, EmailToken.used_at.is_(None))
        .values(used_at=_now())
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        await session.rollback()
        raise _invalid_token()
    return user


async def verify_email(session: AsyncSession, raw_token: str) -> User:
    user = await _consume_email_token(session, raw_token, "verify_email")
    if user.email_verified_at is None:
        user.email_verified_at = _now()
    await session.commit()
    logger.info("Email verified", extra={"user_id": str(user.id)})
    return user


async def reset_password(
    session: AsyncSession, settings: Settings, raw_token: str, new_password: str
) -> User:
    """Set a new password from a reset link; every session of the account is revoked."""
    user = await _consume_email_token(session, raw_token, "password_reset")
    try:
        validate_password(new_password, email=user.email, settings=settings)
    except AppError:
        await session.rollback()  # the token stays usable for a corrected password
        raise
    user.password_hash = hash_password(new_password)
    if user.email_verified_at is None:
        user.email_verified_at = _now()  # the link proved control of the address
    await session.flush()
    await revoke_all_sessions(session, user.id)
    logger.info("Password reset", extra={"user_id": str(user.id)})
    return user
