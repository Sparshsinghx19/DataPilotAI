"""Request guards that run *before* the body is read.

Starlette spools multipart uploads to disk before the route handler (and its dependencies)
run, so checks in handlers cannot stop a large or cross-site upload from being received. This
pure-ASGI middleware, for configured path prefixes:

1. Rejects state-changing requests lacking the required client header (403) without reading
   the body (cross-site guard; the global guard is ``app.core.csrf.CSRFMiddleware``).
2. Rejects bodies over the limit: immediately when ``Content-Length`` is too large, otherwise
   as soon as the streamed byte count crosses it (413). FastAPI converts exceptions raised
   while parsing a form into a 400, so an overflow detected mid-stream replaces whatever
   response the app produced with the 413.
"""

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_response

_STATE_CHANGING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True)
class BodyLimitRule:
    path_prefix: str
    max_bytes: int
    required_header: tuple[str, str] | None = None  # (name, exact value)


class _BodyTooLargeError(Exception):
    pass


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, rules: Sequence[BodyLimitRule]) -> None:
        self.app = app
        # Longest prefix first so specific rules win over general ones.
        self.rules = sorted(rules, key=lambda rule: len(rule.path_prefix), reverse=True)

    def _rule_for(self, path: str) -> BodyLimitRule | None:
        for rule in self.rules:
            if path.startswith(rule.path_prefix):
                return rule
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        method = scope.get("method")
        rule = self._rule_for(scope.get("path", "")) if scope["type"] == "http" else None
        if rule is None or method not in _STATE_CHANGING:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if rule.required_header is not None:
            name, value = rule.required_header
            if headers.get(name) != value:
                await _reject(
                    scope,
                    receive,
                    send,
                    HTTPStatus.FORBIDDEN,
                    "client_header_required",
                    f"Missing required {name} header.",
                )
                return

        declared = headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > rule.max_bytes:
            await _reject_too_large(scope, receive, send)
            return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > rule.max_bytes:
                    exceeded = True
                    raise _BodyTooLargeError
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if exceeded:
                return  # Suppress the app's (e.g. 400 "error parsing the body") response.
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        with contextlib.suppress(_BodyTooLargeError):
            await self.app(scope, limited_receive, guarded_send)
        if exceeded and not response_started:
            await _reject_too_large(scope, receive, send)


async def _reject_too_large(scope: Scope, receive: Receive, send: Send) -> None:
    await _reject(
        scope,
        receive,
        send,
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "file_too_large",
        "The request body exceeds the maximum allowed size.",
    )


async def _reject(
    scope: Scope, receive: Receive, send: Send, status: int, code: str, message: str
) -> None:
    request_id = scope.get("state", {}).get("request_id")
    await error_response(status, code, message, request_id)(scope, receive, send)
