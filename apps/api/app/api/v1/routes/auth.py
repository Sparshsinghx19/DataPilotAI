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
from app.core.rate_limit import enforce
from app.core.security import fingerprint
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    SessionResponse,
    UpdateProfileRequest,
)
from app.schemas.errors import ErrorResponse
from app.services import auth as service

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


@router.post(
    "/register",
    response_model=SessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and personal workspace, and sign in",
    responses=_ERRORS,
)
async def register_endpoint(
    request: Request,
    response: Response,
    body: RegisterRequest,
    session: DbSessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> SessionResponse:
    await enforce(
        limiter,
        f"register:ip:{fingerprint(client_ip(request))}",
        limit=settings.rate_limit_register_per_ip,
        window_seconds=settings.rate_limit_register_window_seconds,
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
    return await service.session_response(session, user)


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
