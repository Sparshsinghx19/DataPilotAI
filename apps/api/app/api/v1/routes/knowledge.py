"""Knowledge Assistant endpoints: grounded Q&A, conversations, diagnostics."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from app.api.deps import DbSessionDep, KnowledgeRuntimeDep, WorkspaceDep, rate_limit
from app.schemas.errors import ErrorResponse
from app.schemas.knowledge import (
    ConversationCreateRequest,
    ConversationListResponse,
    ConversationResponse,
    KnowledgeAnswerResponse,
    KnowledgeQueryRequest,
    KnowledgeStatusResponse,
    MessageListResponse,
)
from app.services import knowledge as service

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

_ERRORS: dict[int | str, dict[str, object]] = {
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    502: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
    504: {"model": ErrorResponse},
}


@router.post(
    "/query",
    response_model=KnowledgeAnswerResponse,
    summary="Ask a question; returns a grounded answer with validated citations",
    dependencies=[rate_limit("ai")],
    responses=_ERRORS,
)
async def query_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    ctx: WorkspaceDep,
    body: KnowledgeQueryRequest,
) -> KnowledgeAnswerResponse:
    return await service.answer_question(session, runtime, ctx, body)


@router.get("/status", response_model=KnowledgeStatusResponse, summary="Component diagnostics")
async def status_endpoint(
    session: DbSessionDep, runtime: KnowledgeRuntimeDep, ctx: WorkspaceDep
) -> KnowledgeStatusResponse:
    return await service.knowledge_status(session, runtime, ctx)


@router.post(
    "/conversations",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a conversation",
    responses=_ERRORS,
)
async def create_conversation_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, body: ConversationCreateRequest | None = None
) -> ConversationResponse:
    return await service.create_conversation(session, ctx, body.title if body else None)


@router.get("/conversations", response_model=ConversationListResponse, summary="List conversations")
async def list_conversations_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> ConversationListResponse:
    return await service.list_conversations(session, ctx, limit=limit, offset=offset)


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
    summary="Get a conversation",
    responses=_ERRORS,
)
async def get_conversation_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, conversation_id: UUID
) -> ConversationResponse:
    return await service.get_conversation(session, ctx, conversation_id)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=MessageListResponse,
    summary="List messages (oldest first) with their citations",
    responses=_ERRORS,
)
async def list_messages_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    conversation_id: UUID,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> MessageListResponse:
    return await service.list_messages(session, ctx, conversation_id, limit=limit, offset=offset)


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a conversation and its messages",
    responses=_ERRORS,
)
async def delete_conversation_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, conversation_id: UUID
) -> Response:
    await service.delete_conversation(session, ctx, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
