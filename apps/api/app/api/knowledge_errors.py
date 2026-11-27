"""Translate knowledge-pipeline and database failures into the standard error envelope.

Only the stable error code and a fixed, client-safe message are returned. Underlying
exception text (which may contain paths, SQL or upstream bodies) is logged, never sent.
"""

import logging
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError

from app.core.errors import error_response
from app.knowledge.types import KnowledgeError

logger = logging.getLogger(__name__)

# code -> (HTTP status, client-safe message)
_KNOWLEDGE_ERRORS: dict[str, tuple[int, str]] = {
    "unsupported_file_type": (400, "Only PDF, Markdown (.md) and text (.txt) files are supported."),
    "empty_file": (400, "The uploaded file is empty."),
    "file_type_mismatch": (400, "The file content does not match its extension."),
    "file_too_large": (413, "The file exceeds the maximum allowed size."),
    "invalid_storage_key": (400, "Invalid document reference."),
    "file_missing": (409, "The stored file for this document is missing."),
    "storage_io_error": (500, "The file could not be stored."),
    "invalid_question": (422, "The question must not be empty."),
    "question_too_long": (422, "The question is too long."),
    "embedding_model_unavailable": (503, "The embedding model is unavailable."),
    "embedding_failed": (503, "Embedding generation failed."),
    "vector_store_unavailable": (503, "The vector index is unavailable."),
    "vector_store_error": (503, "The vector index returned an error."),
    "embedding_model_mismatch": (
        409,
        "The vector index uses a different embedding model. Set a new "
        "CHROMA_COLLECTION_NAME (or delete the collection) and re-index all documents.",
    ),
    "llm_not_configured": (
        503,
        "No language model is configured. Set LLM_BASE_URL and LLM_MODEL to enable answers.",
    ),
    "llm_unavailable": (503, "The language model provider is unavailable."),
    "llm_timeout": (504, "The language model did not respond in time."),
    "llm_rate_limited": (503, "The language model provider is rate limiting requests."),
    "llm_auth_failed": (502, "The language model provider rejected the configured credentials."),
    "llm_invalid_response": (502, "The language model returned an invalid response."),
}


async def _handle_knowledge_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, KnowledgeError)  # noqa: S101 - narrowing for the type checker
    status, message = _KNOWLEDGE_ERRORS.get(
        exc.code, (500, "The knowledge service failed to process the request.")
    )
    log = logger.error if status >= 500 else logger.info
    log("Knowledge request failed", extra={"error_code": exc.code, "status_code": status})
    return error_response(status, exc.code, message, getattr(request.state, "request_id", None))


async def _handle_database_error(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Database unavailable", extra={"error_type": type(exc).__name__})
    return error_response(
        HTTPStatus.SERVICE_UNAVAILABLE,
        "database_unavailable",
        "The database is unavailable. Try again shortly.",
        getattr(request.state, "request_id", None),
    )


def register_knowledge_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(KnowledgeError, _handle_knowledge_error)
    # Connection-level failures only (asyncpg raises ConnectionRefusedError unwrapped when the
    # server is down). Constraint violations and other DBAPI errors stay 500 / service-handled.
    for exc_type in (OperationalError, InterfaceError, ConnectionRefusedError):
        app.add_exception_handler(exc_type, _handle_database_error)
