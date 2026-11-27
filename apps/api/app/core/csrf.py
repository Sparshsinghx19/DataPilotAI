"""Global CSRF / Origin guard for state-changing requests (pure ASGI, runs before the body).

Session cookies are ``SameSite=Lax``, and every unsafe request (POST, PUT, PATCH, DELETE) must:

1. carry ``X-DataPilot-Client: web``. A custom header cannot be sent cross-origin without a
   CORS preflight, which only allowlisted origins pass; and
2. if the browser sends ``Origin``, it must be in the CORS allowlist. Requests without
   ``Origin`` come from non-browser clients, to which CSRF does not apply.

This replaces the per-route opt-in guard (``POST /datasets`` previously had none).
"""

from __future__ import annotations

from collections.abc import Iterable
from http import HTTPStatus

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import error_response

CLIENT_HEADER = "X-DataPilot-Client"
CLIENT_HEADER_VALUE = "web"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class CSRFMiddleware:
    def __init__(self, app: ASGIApp, *, allowed_origins: Iterable[str]) -> None:
        self.app = app
        self.allowed_origins = frozenset(origin.rstrip("/") for origin in allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in UNSAFE_METHODS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is not None and origin.rstrip("/") not in self.allowed_origins:
            code, message = "origin_not_allowed", "Request origin is not allowed."
        elif headers.get(CLIENT_HEADER) != CLIENT_HEADER_VALUE:
            code, message = "client_header_required", f"Missing required {CLIENT_HEADER} header."
        else:
            await self.app(scope, receive, send)
            return
        request_id = scope.get("state", {}).get("request_id")
        response = error_response(HTTPStatus.FORBIDDEN, code, message, request_id)
        await response(scope, receive, send)
