"""Structured logging configuration.

Logs are written to stdout as one JSON object per line (``LOG_FORMAT=json``) or as
human-readable lines for local development (``LOG_FORMAT=console``). The active request
ID is attached to every record emitted while a request is being processed.

Never pass secrets, credentials, raw uploaded content, or full connection strings in
log messages or ``extra`` fields.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

# Attributes present on every LogRecord; anything else came from ``extra=...``.
_STANDARD_RECORD_ATTRS = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", None, None))
) | {"message", "asctime", "request_id", "taskName", "color_message"}  # uvicorn ANSI copy


# ``extra`` keys whose values may carry document text, prompts, answers or credentials.
# They are never written to logs, whatever a caller passes (defence in depth).
_REDACTED_KEYS = frozenset(
    {
        "prompt",
        "messages",
        "content",
        "text",
        "question",
        "answer",
        "chunk",
        "chunks",
        "excerpt",
        "document_text",
        "api_key",
        "authorization",
        "password",
        "secret",
        "token",
    }
)
_MAX_EXTRA_VALUE_CHARS = 500


def _safe_value(key: str, value: Any) -> Any:
    if key.lower() in _REDACTED_KEYS:
        return "[redacted]"
    if isinstance(value, str) and len(value) > _MAX_EXTRA_VALUE_CHARS:
        return value[:_MAX_EXTRA_VALUE_CHARS] + "...[truncated]"
    return value


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {
        key: _safe_value(key, value)
        for key, value in record.__dict__.items()
        if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_")
    }


class RequestIdFilter(logging.Filter):
    """Copy the current request ID from context onto each log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        return True


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = request_id
        payload.update(_extra_fields(record))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class ConsoleFormatter(logging.Formatter):
    """Readable single-line format for local development."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        request_id = getattr(record, "request_id", None) or "-"
        extras = " ".join(f"{key}={value}" for key, value in _extra_fields(record).items())
        prefix = f"{timestamp} {record.levelname:<7} {record.name} [{request_id}]"
        line = f"{prefix} {record.getMessage()}"
        if extras:
            line = f"{line} | {extras}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def configure_logging(settings: Settings) -> None:
    """Install a single stdout handler on the root logger and route uvicorn logs through it."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(JsonFormatter() if settings.log_format == "json" else ConsoleFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(settings.log_level)

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # Request logging is done by RequestContextMiddleware (with request IDs and timings).
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
