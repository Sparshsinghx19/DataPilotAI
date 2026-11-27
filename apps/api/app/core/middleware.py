"""Request-context ASGI middleware: request IDs, access logging, and last-resort error handling.

Implemented as a pure ASGI middleware (not ``BaseHTTPMiddleware``) so it is safe for
streaming responses, which later milestones use for LLM output.
"""

import logging
import re
import time
from http import HTTPStatus
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response
from app.core.logging import request_id_ctx

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
# Probes hit these constantly; log them at DEBUG to keep INFO logs useful.
_QUIET_PATH_PREFIXES = ("/api/v1/health/",)

logger = logging.getLogger("app.request")


def resolve_request_id(incoming: str | None) -> str:
    """Reuse a well-formed caller-supplied request ID, otherwise generate a new one."""
    if incoming and _VALID_REQUEST_ID.fullmatch(incoming):
        return incoming
    return uuid4().hex


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_ctx.set(request_id)
        started_at = time.perf_counter()
        status_code = HTTPStatus.INTERNAL_SERVER_ERROR.value
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        path: str = scope.get("path", "")
        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception(
                "Unhandled exception while processing request",
                extra={"method": scope.get("method"), "path": path},
            )
            if response_started:
                # Headers already sent; the connection can only be aborted.
                raise
            response = error_response(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "internal_error",
                "An unexpected error occurred.",
                request_id,
            )
            await response(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
            level = logging.DEBUG if path.startswith(_QUIET_PATH_PREFIXES) else logging.INFO
            # Path only: query strings may carry sensitive values.
            logger.log(
                level,
                "Request completed",
                extra={
                    "method": scope.get("method"),
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            request_id_ctx.reset(token)
