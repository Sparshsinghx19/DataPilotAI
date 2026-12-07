"""Knowledge Assistant orchestration: conversations, grounded Q&A, and diagnostics.

Milestone 3 should reuse ``KnowledgeRetriever.retrieve`` (app.knowledge.retrieval) directly
for knowledge search; this module adds conversation persistence and answer generation.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.knowledge.generation import generate_grounded_answer, retrieval_only_answer
from app.knowledge.runtime import KnowledgeRuntime
from app.knowledge.types import (
    IN_PROGRESS_STATUSES,
    SUPPORTED_EXTENSIONS,
    HistoryTurn,
    KnowledgeError,
    RetrievedSource,
)
from app.models.knowledge import (
    DocumentChunk,
    KnowledgeConversation,
    KnowledgeDocument,
    KnowledgeMessage,
)
from app.schemas.knowledge import (
    AnswerTimings,
    CitationResponse,
    ComponentState,
    ConversationListResponse,
    ConversationResponse,
    DocumentCounts,
    EmbeddingStatus,
    KnowledgeAnswerResponse,
    KnowledgeLimits,
    KnowledgeQueryRequest,
    KnowledgeStatusResponse,
    LLMStatus,
    MessageListResponse,
    MessageResponse,
    TokenUsage,
    VectorStoreStatus,
)
from app.services import ai_consent
from app.services.usage import MeteredLLM, UsageMeter

logger = logging.getLogger(__name__)

DEFAULT_TITLE = "New conversation"
EXCERPT_MAX_CHARS = 1500
PROBE_TIMEOUT_SECONDS = 3.0


# --------------------------------------------------------------------------------------------
# Citations
# --------------------------------------------------------------------------------------------


def citation_from_source(source: RetrievedSource) -> CitationResponse:
    excerpt = source.content
    if len(excerpt) > EXCERPT_MAX_CHARS:
        excerpt = excerpt[:EXCERPT_MAX_CHARS].rstrip() + "…"
    return CitationResponse(
        source_id=source.source_id,
        document_id=source.document_id,
        document_name=source.document_name,
        original_filename=source.original_filename,
        chunk_id=source.chunk_id,
        chunk_index=source.chunk_index,
        page_number=source.page_number,
        section=" › ".join(source.section_path) or None,
        excerpt=excerpt,
        similarity=round(source.similarity, 4),
    )


def _message_response(message: KnowledgeMessage) -> MessageResponse:
    return MessageResponse(
        id=message.id,
        conversation_id=message.conversation_id,
        role=cast(Any, message.role),
        content=message.content,
        status=cast(Any, message.status),
        citations=[CitationResponse.model_validate(c) for c in message.citations or []],
        created_at=message.created_at,
    )


# --------------------------------------------------------------------------------------------
# Conversations
# --------------------------------------------------------------------------------------------


def _own_conversations(ctx: WorkspaceContext) -> list[Any]:
    """Conversations are private to their creator within the workspace."""
    return [
        KnowledgeConversation.workspace_id == ctx.workspace_id,
        KnowledgeConversation.created_by_user_id == ctx.user_id,
    ]


async def _conversation_or_404(
    session: AsyncSession, ctx: WorkspaceContext, conversation_id: UUID
) -> KnowledgeConversation:
    conversation = await session.scalar(
        select(KnowledgeConversation).where(
            KnowledgeConversation.id == conversation_id, *_own_conversations(ctx)
        )
    )
    if conversation is None:
        raise AppError("Conversation not found.", code="conversation_not_found", status_code=404)
    return conversation


async def _message_count(session: AsyncSession, conversation: KnowledgeConversation) -> int:
    return (
        await session.scalar(
            select(func.count())
            .select_from(KnowledgeMessage)
            .where(
                KnowledgeMessage.workspace_id == conversation.workspace_id,
                KnowledgeMessage.conversation_id == conversation.id,
            )
        )
        or 0
    )


def _conversation_response(conversation: KnowledgeConversation, count: int) -> ConversationResponse:
    return ConversationResponse(
        id=conversation.id,
        title=conversation.title,
        message_count=count,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


async def create_conversation(
    session: AsyncSession, ctx: WorkspaceContext, title: str | None
) -> ConversationResponse:
    clean = " ".join((title or "").split())[:200] or DEFAULT_TITLE
    conversation = KnowledgeConversation(
        workspace_id=ctx.workspace_id, created_by_user_id=ctx.user_id, title=clean
    )
    session.add(conversation)
    await session.commit()
    return _conversation_response(conversation, 0)


async def list_conversations(
    session: AsyncSession, ctx: WorkspaceContext, *, limit: int, offset: int
) -> ConversationListResponse:
    own = _own_conversations(ctx)
    total = (
        await session.scalar(select(func.count()).select_from(KnowledgeConversation).where(*own))
        or 0
    )
    counts = (
        select(KnowledgeMessage.conversation_id, func.count().label("n"))
        .where(KnowledgeMessage.workspace_id == ctx.workspace_id)
        .group_by(KnowledgeMessage.conversation_id)
        .subquery()
    )
    rows = await session.execute(
        select(KnowledgeConversation, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.conversation_id == KnowledgeConversation.id)
        .where(*own)
        .order_by(KnowledgeConversation.updated_at.desc(), KnowledgeConversation.id)
        .offset(offset)
        .limit(limit)
    )
    return ConversationListResponse(
        items=[_conversation_response(conv, int(n)) for conv, n in rows.all()],
        total=total,
        limit=limit,
        offset=offset,
    )


async def get_conversation(
    session: AsyncSession, ctx: WorkspaceContext, conversation_id: UUID
) -> ConversationResponse:
    conversation = await _conversation_or_404(session, ctx, conversation_id)
    return _conversation_response(conversation, await _message_count(session, conversation))


async def list_messages(
    session: AsyncSession,
    ctx: WorkspaceContext,
    conversation_id: UUID,
    *,
    limit: int,
    offset: int,
) -> MessageListResponse:
    conversation = await _conversation_or_404(session, ctx, conversation_id)
    total = await _message_count(session, conversation)
    rows = await session.scalars(
        select(KnowledgeMessage)
        .where(
            KnowledgeMessage.workspace_id == ctx.workspace_id,
            KnowledgeMessage.conversation_id == conversation.id,
        )
        .order_by(KnowledgeMessage.created_at, KnowledgeMessage.id)
        .offset(offset)
        .limit(limit)
    )
    return MessageListResponse(
        items=[_message_response(m) for m in rows], total=total, limit=limit, offset=offset
    )


async def delete_conversation(
    session: AsyncSession, ctx: WorkspaceContext, conversation_id: UUID
) -> None:
    conversation = await _conversation_or_404(session, ctx, conversation_id)
    await session.execute(
        delete(KnowledgeMessage).where(
            KnowledgeMessage.workspace_id == ctx.workspace_id,
            KnowledgeMessage.conversation_id == conversation.id,
        )
    )
    await session.execute(
        delete(KnowledgeConversation).where(
            KnowledgeConversation.id == conversation.id, *_own_conversations(ctx)
        )
    )
    await session.commit()


async def _recent_history(
    session: AsyncSession, conversation: KnowledgeConversation, max_turns: int
) -> list[HistoryTurn]:
    if max_turns <= 0:
        return []
    rows = await session.scalars(
        select(KnowledgeMessage)
        .where(
            KnowledgeMessage.workspace_id == conversation.workspace_id,
            KnowledgeMessage.conversation_id == conversation.id,
        )
        .order_by(KnowledgeMessage.created_at.desc(), KnowledgeMessage.id.desc())
        .limit(max_turns)
    )
    return [HistoryTurn(role=cast(Any, m.role), content=m.content) for m in reversed(list(rows))]


# --------------------------------------------------------------------------------------------
# Question answering
# --------------------------------------------------------------------------------------------


async def answer_question(
    session: AsyncSession,
    runtime: KnowledgeRuntime,
    ctx: WorkspaceContext,
    request: KnowledgeQueryRequest,
) -> KnowledgeAnswerResponse:
    settings = runtime.settings
    if len(request.question) > settings.rag_question_max_chars:
        raise KnowledgeError("question_too_long")

    conversation: KnowledgeConversation | None = None
    history: list[HistoryTurn] = []
    user_message: KnowledgeMessage | None = None
    if request.conversation_id is not None:
        conversation = await _conversation_or_404(session, ctx, request.conversation_id)
        history = await _recent_history(session, conversation, settings.rag_history_messages)
        # Retry after a failed answer: reuse the trailing unanswered identical question instead
        # of storing it twice (the client resends the same text).
        if history and history[-1].role == "user" and history[-1].content == request.question:
            user_message = await session.scalar(
                select(KnowledgeMessage)
                .where(
                    KnowledgeMessage.workspace_id == conversation.workspace_id,
                    KnowledgeMessage.conversation_id == conversation.id,
                )
                .order_by(KnowledgeMessage.created_at.desc(), KnowledgeMessage.id.desc())
                .limit(1)
            )
            history = history[:-1]
        else:
            user_message = KnowledgeMessage(
                workspace_id=conversation.workspace_id,
                conversation_id=conversation.id,
                role="user",
                content=request.question,
            )
            session.add(user_message)
        if conversation.title == DEFAULT_TITLE:
            conversation.title = " ".join(request.question.split())[:80]
        conversation.updated_at = datetime.now(UTC)
        # Commit now: the question stays in history even if generation fails.
        await session.commit()

    retrieval_started = time.perf_counter()
    retrieval = await runtime.retriever.retrieve(
        session,
        request.question,
        workspace_id=ctx.workspace_id,
        document_ids=request.document_ids,
        top_k=request.top_k,
    )
    retrieval_ms = (time.perf_counter() - retrieval_started) * 1000
    # Sources are plain dataclasses: end the read transaction so no pooled connection sits
    # idle-in-transaction while the LLM generates (up to LLM_TIMEOUT_SECONDS x retries).
    await session.commit()

    llm = runtime.llm
    # External provider without this workspace's consent: no model call; the answer is the
    # retrieved passages, labelled retrieval-only (never a silent fallback either way).
    retrieval_only = llm is not None and not await ai_consent.external_ai_allowed(
        session, settings, ctx
    )
    if retrieval_only:
        llm = None
    if llm is not None and runtime.sessions is not None:
        # Quota-checked and metered per call (reserved before the provider is contacted).
        llm = MeteredLLM(
            llm,
            UsageMeter(runtime.sessions, settings),
            ctx,
            operation="knowledge_query",
        )
    answer = (
        retrieval_only_answer(retrieval)
        if retrieval_only
        else await generate_grounded_answer(
            question=request.question,
            retrieval=retrieval,
            history=history,
            llm=llm,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
            max_history_turns=settings.rag_history_messages,
        )
    )

    citations = [citation_from_source(s) for s in answer.cited]
    sources = [citation_from_source(s) for s in answer.sources]
    usage = TokenUsage(
        prompt_tokens=answer.llm.prompt_tokens if answer.llm else None,
        completion_tokens=answer.llm.completion_tokens if answer.llm else None,
    )
    assistant_message: KnowledgeMessage | None = None
    if conversation is not None:
        assistant_message = KnowledgeMessage(
            workspace_id=conversation.workspace_id,
            conversation_id=conversation.id,
            role="assistant",
            content=answer.answer,
            status=answer.status,
            citations=[c.model_dump(mode="json") for c in citations],
            retrieval_metadata={
                "diagnostics": asdict(answer.retrieval),
                "model": answer.llm.model if answer.llm else None,
                "usage": usage.model_dump(),
                "unknown_citations": answer.unknown_citations,
                "source_chunk_ids": [str(s.chunk_id) for s in answer.sources],
            },
        )
        session.add(assistant_message)
        conversation.updated_at = datetime.now(UTC)
        await session.commit()

    logger.info(
        "Knowledge query answered",
        extra={
            "workspace_id": str(ctx.workspace_id),
            "answer_status": answer.status,
            "sources": len(sources),
            "cited": len(citations),
            "unknown_citations": len(answer.unknown_citations),
            "retrieval_ms": round(retrieval_ms, 1),
            "generation_ms": round(answer.generation_ms, 1),
            "llm_model": answer.llm.model if answer.llm else None,
        },
    )
    return KnowledgeAnswerResponse(
        status=answer.status,
        answer=answer.answer,
        citations=citations,
        sources=sources,
        unknown_citations_removed=len(answer.unknown_citations),
        conversation_id=conversation.id if conversation else None,
        user_message_id=user_message.id if user_message else None,
        assistant_message_id=assistant_message.id if assistant_message else None,
        model=answer.llm.model if answer.llm else None,
        usage=usage,
        timings=AnswerTimings(
            retrieval_ms=round(retrieval_ms, 1), generation_ms=round(answer.generation_ms, 1)
        ),
    )


# --------------------------------------------------------------------------------------------
# Diagnostics
# --------------------------------------------------------------------------------------------


async def knowledge_status(
    session: AsyncSession, runtime: KnowledgeRuntime, ctx: WorkspaceContext
) -> KnowledgeStatusResponse:
    """Component health plus counts for the caller's workspace only (never global totals)."""
    settings = runtime.settings
    embeddings = runtime.embeddings

    embedding_state: ComponentState = "ok" if embeddings.is_loaded else "not_loaded"
    embedding = EmbeddingStatus(
        status=embedding_state,
        model=embeddings.model_id,
        dimension=embeddings.dimension if embeddings.is_loaded else None,
    )

    vector_state, _global_count = await runtime.probe_vector_store(PROBE_TIMEOUT_SECONDS)
    vector_count: int | None = None
    if vector_state == "ok":
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
                vector_count = await asyncio.to_thread(
                    runtime.vector_store.count_workspace, str(ctx.workspace_id)
                )
        except Exception as exc:
            logger.warning("Vector count failed", extra={"error_type": type(exc).__name__})

    llm_state: ComponentState
    if runtime.llm is None:
        llm_state = "not_configured"
    else:
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_SECONDS + 2):
                await runtime.llm.health_check()
            llm_state = "ok"
        except Exception as exc:
            logger.warning("LLM probe failed", extra={"error_type": type(exc).__name__})
            llm_state = "unavailable"

    status_rows = await session.execute(
        select(KnowledgeDocument.status, func.count())
        .where(KnowledgeDocument.workspace_id == ctx.workspace_id)
        .group_by(KnowledgeDocument.status)
    )
    by_status: dict[str, int] = {status: int(count) for status, count in status_rows}
    chunk_total = (
        await session.scalar(
            select(func.count())
            .select_from(DocumentChunk)
            .where(DocumentChunk.workspace_id == ctx.workspace_id)
        )
        or 0
    )

    return KnowledgeStatusResponse(
        embedding=embedding,
        vector_store=VectorStoreStatus(
            status=vector_state,
            collection=settings.chroma_collection_name,
            vector_count=vector_count,
        ),
        llm=LLMStatus(
            status=llm_state,
            model=settings.llm_model if runtime.llm is not None else None,
            endpoint_host=runtime.llm_endpoint_host,
        ),
        documents=DocumentCounts(
            total=sum(by_status.values()),
            indexed=by_status.get("indexed", 0),
            processing=sum(n for s, n in by_status.items() if s in IN_PROGRESS_STATUSES),
            failed=by_status.get("failed", 0),
            chunks=chunk_total,
        ),
        limits=KnowledgeLimits(
            max_upload_bytes=settings.document_max_bytes,
            supported_extensions=sorted(SUPPORTED_EXTENSIONS),
            default_top_k=settings.rag_top_k,
            max_top_k=settings.rag_max_top_k,
            min_similarity=settings.rag_min_similarity,
            chunk_size_tokens=settings.chunk_size_tokens,
            chunk_overlap_tokens=settings.chunk_overlap_tokens,
            question_max_chars=settings.rag_question_max_chars,
        ),
    )
