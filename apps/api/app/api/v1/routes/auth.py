"""Authentication and account endpoints (first-party sessions, architecture D24)."""

from fastapi import APIRouter, Request, Response, status

from app.api.deps import (
    CurrentSessionDep,
    DbSessionDep,
    RateLimiterDep,
    SettingsDep,
    client_ip,
)
from app.core.config import Settings
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter, enforce
from app.core.security import fingerprint
from app.core.turnstile import verify_turnstile
from app.schemas.auth import (
    AcceptedResponse,
    AuthOptionsResponse,
    ChangePasswordRequest,
    EmailActionRequest,
    LoginRequest,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
    SessionResponse,
    TokenRequest,
    UpdateProfileRequest,
)
from app.schemas.errors import ErrorResponse
from app.services import auth as service
from app.services import email as mail

router = APIRouter(prefix="/auth", tags=["auth"])

_ERRORS: dict[int | str, dict[str, object]] = {
    400: {"model": ErrorResponse},
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


def _set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_absolute_days * 86400,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def _clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


_DAY = 86_400
_CHECK_EMAIL = "If the address can be used, a link is on its way. Check your inbox."


@router.get(
    "/options",
    response_model=AuthOptionsResponse,
    summary="Public sign-up and account recovery options of this deployment",
)
async def options_endpoint(settings: SettingsDep) -> AuthOptionsResponse:
    return AuthOptionsResponse(
        registration_enabled=settings.registration_enabled,
        email_verification_required=settings.require_email_verification,
        password_reset_available=settings.email_configured,
        turnstile_site_key=settings.turnstile_site_key if settings.turnstile_configured else None,
    )


async def _email_budget(limiter: RateLimiter, settings: Settings, email: str) -> bool:
    """Per-address email budget. False (silently skip) when exhausted: no enumeration signal."""
    try:
        await enforce(
            limiter,
            f"email:addr:{fingerprint(email.strip().lower())}",
            limit=settings.rate_limit_email_per_address,
            window_seconds=settings.rate_limit_email_window_seconds,
        )
    except AppError as exc:
        if exc.code == "rate_limited":
            return False
        raise
    return True


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and personal workspace (signs in unless verification is required)",
    responses=_ERRORS,
)
async def register_endpoint(
    request: Request,
    response: Response,
    body: RegisterRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> RegisterResponse:
    if not settings.registration_enabled:
        raise AppError(
            "Sign-up is not open on this deployment.", code="registration_closed", status_code=403
        )
    ip = client_ip(request)
    await enforce(
        limiter,
        f"register:ip:{fingerprint(ip)}",
        limit=settings.rate_limit_register_per_ip,
        window_seconds=settings.rate_limit_register_window_seconds,
    )
    await verify_turnstile(settings, body.captcha_token, ip)
    if settings.require_email_verification:
        return await _register_with_verification(
            request, response, body, session, settings, limiter
        )
    if settings.global_registrations_per_day:
        await enforce(
            limiter,
            "global:register",
            limit=settings.global_registrations_per_day,
            window_seconds=_DAY,
        )
    user = await service.register_user(
        session,
        settings,
        email=body.email,
        password=body.password,
        display_name=body.display_name,
    )
    token = await service.create_session(
        session,
        settings,
        user,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(response, settings, token)
    _no_store(response)
    return RegisterResponse(
        verification_required=False, session=await service.session_response(session, user)
    )


async def _register_with_verification(
    request: Request,
    response: Response,
    body: RegisterRequest,
    session: DbSessionDep,
    settings: Settings,
    limiter: RateLimiter,
) -> RegisterResponse:
    """Same answer for new and existing addresses; the inbox owner learns which it was."""
    sender = mail.EmailSender(settings)
    normalized = service.normalize_email(body.email)
    service.validate_password(body.password, email=normalized, settings=settings)
    response.status_code = status.HTTP_202_ACCEPTED
    _no_store(response)
    accepted = RegisterResponse(verification_required=True, message=_CHECK_EMAIL)
    existing = await service.find_user_by_email(session, normalized)
    if existing is not None or await _address_taken(session, normalized):
        if existing is not None and await _email_budget(limiter, settings, normalized):
            await sender.send(mail.account_exists_message(settings, normalized), limiter)
        return accepted
    if settings.global_registrations_per_day:
        await enforce(
            limiter,
            "global:register",
            limit=settings.global_registrations_per_day,
            window_seconds=_DAY,
        )
    try:
        user = await service.register_user(
            session,
            settings,
            email=normalized,
            password=body.password,
            display_name=body.display_name,
        )
    except AppError as exc:
        if exc.code == "email_taken":  # lost a race with a concurrent sign-up
            return accepted
        raise
    if await _email_budget(limiter, settings, normalized):
        token = await service.issue_email_token(session, settings, user, "verify_email")
        await sender.send(mail.verification_message(settings, normalized, token), limiter)
    return accepted


async def _address_taken(session: DbSessionDep, normalized: str) -> bool:
    from sqlalchemy import select

    from app.models.identity import User

    return await session.scalar(select(User.id).where(User.email == normalized)) is not None


async def _recovery_guard(
    request: Request, body: EmailActionRequest, settings: Settings, limiter: RateLimiter
) -> None:
    ip = client_ip(request)
    await enforce(
        limiter,
        f"recovery:ip:{fingerprint(ip)}",
        limit=settings.rate_limit_recovery_per_ip,
        window_seconds=settings.rate_limit_recovery_window_seconds,
    )
    await verify_turnstile(settings, body.captcha_token, ip)
    if not settings.email_configured:
        raise AppError(
            "Email is not available on this deployment.", code="email_unavailable", status_code=503
        )


@router.post(
    "/verify-email",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Confirm an email address with the emailed single-use token",
    responses=_ERRORS,
)
async def verify_email_endpoint(
    request: Request,
    body: TokenRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> Response:
    await enforce(
        limiter,
        f"recovery:ip:{fingerprint(client_ip(request))}",
        limit=settings.rate_limit_recovery_per_ip,
        window_seconds=settings.rate_limit_recovery_window_seconds,
    )
    await service.verify_email(session, body.token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/verify-email/resend",
    response_model=AcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send a new confirmation link (same answer whether or not the address exists)",
    responses=_ERRORS,
)
async def resend_verification_endpoint(
    request: Request,
    body: EmailActionRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> AcceptedResponse:
    await _recovery_guard(request, body, settings, limiter)
    user = await service.find_user_by_email(session, body.email)
    if (
        user is not None
        and user.email_verified_at is None
        and await _email_budget(limiter, settings, user.email)
    ):
        token = await service.issue_email_token(session, settings, user, "verify_email")
        await mail.EmailSender(settings).send(
            mail.verification_message(settings, user.email, token), limiter
        )
    return AcceptedResponse(message=_CHECK_EMAIL)


@router.post(
    "/password-reset",
    response_model=AcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Email a password reset link (same answer whether or not the address exists)",
    responses=_ERRORS,
)
async def request_password_reset_endpoint(
    request: Request,
    body: EmailActionRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> AcceptedResponse:
    await _recovery_guard(request, body, settings, limiter)
    user = await service.find_user_by_email(session, body.email)
    if user is not None and await _email_budget(limiter, settings, user.email):
        token = await service.issue_email_token(session, settings, user, "password_reset")
        await mail.EmailSender(settings).send(
            mail.reset_message(settings, user.email, token), limiter
        )
    return AcceptedResponse(message=_CHECK_EMAIL)


@router.post(
    "/password-reset/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Set a new password with the emailed token; signs out every session",
    responses=_ERRORS,
)
async def confirm_password_reset_endpoint(
    request: Request,
    body: ResetPasswordRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> Response:
    await enforce(
        limiter,
        f"recovery:ip:{fingerprint(client_ip(request))}",
        limit=settings.rate_limit_recovery_per_ip,
        window_seconds=settings.rate_limit_recovery_window_seconds,
    )
    await service.reset_password(session, settings, body.token, body.new_password)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response, settings)
    return response


@router.post("/login", response_model=SessionResponse, summary="Sign in", responses=_ERRORS)
async def login_endpoint(
    request: Request,
    response: Response,
    body: LoginRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> SessionResponse:
    window = settings.rate_limit_login_window_seconds
    await enforce(
        limiter,
        f"login:ip:{fingerprint(client_ip(request))}",
        limit=settings.rate_limit_login_per_ip,
        window_seconds=window,
    )
    await enforce(
        limiter,
        f"login:email:{fingerprint(body.email.strip().lower())}",
        limit=settings.rate_limit_login_per_email,
        window_seconds=window,
    )
    user = await service.authenticate(session, email=body.email, password=body.password)
    if settings.require_email_verification and user.email_verified_at is None:
        # Only reachable with the correct password, so it reveals nothing to a guesser.
        raise AppError(
            "Confirm your email address before signing in. Check your inbox for the link.",
            code="email_not_verified",
            status_code=403,
        )
    # Session fixation defence: any session presented with the login is revoked; a new
    # token is always issued.
    await service.revoke_session_token(session, request.cookies.get(settings.session_cookie_name))
    token = await service.create_session(
        session,
        settings,
        user,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(response, settings, token)
    _no_store(response)
    return await service.session_response(session, user)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out (revokes this session server-side)",
    responses=_ERRORS,
)
async def logout_endpoint(
    request: Request, session: DbSessionDep, settings: SettingsDep
) -> Response:
    await service.revoke_session_token(session, request.cookies.get(settings.session_cookie_name))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response, settings)
    return response


@router.post(
    "/logout-all",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out of every session of this account",
    responses=_ERRORS,
)
async def logout_all_endpoint(
    current: CurrentSessionDep, session: DbSessionDep, settings: SettingsDep
) -> Response:
    await service.revoke_all_sessions(session, current[0].user_id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response, settings)
    return response


@router.get(
    "/me", response_model=SessionResponse, summary="Current user and workspaces", responses=_ERRORS
)
async def me_endpoint(
    response: Response, current: CurrentSessionDep, session: DbSessionDep
) -> SessionResponse:
    _no_store(response)
    return await service.session_response(session, current[1])


@router.patch("/me", response_model=SessionResponse, summary="Update profile", responses=_ERRORS)
async def update_me_endpoint(
    body: UpdateProfileRequest, current: CurrentSessionDep, session: DbSessionDep
) -> SessionResponse:
    user = await service.update_profile(session, current[1], display_name=body.display_name)
    return await service.session_response(session, user)


@router.post(
    "/password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change password; signs out all other sessions",
    responses=_ERRORS,
)
async def change_password_endpoint(
    request: Request,
    body: ChangePasswordRequest,
    current: CurrentSessionDep,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> Response:
    await enforce(
        limiter,
        f"password:user:{current[0].user_id}",
        limit=settings.rate_limit_login_per_email,
        window_seconds=settings.rate_limit_login_window_seconds,
    )
    user = current[1]
    await service.change_password(
        session,
        settings,
        user,
        current_password=body.current_password,
        new_password=body.new_password,
    )
    token = await service.create_session(
        session,
        settings,
        user,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _set_session_cookie(response, settings, token)
    return response
