"""External AI processing consent (M8).

When the configured LLM is operated by a third party (``LLM_EXTERNAL=true``), document excerpts
(Knowledge Assistant answers) and policy notes/excerpts (pipeline planning) reach that provider
only for a workspace whose owner or admin opted in. The decision is stored on the workspace,
enforced here on the server for every request, and revocable at any time. Without consent:

- Knowledge questions are answered **retrieval-only** (matching passages with citations, no
  model call), and the response says so explicitly (``status="retrieval_only"``).
- Planning requests that ask for policy documents or include policy notes are refused with
  ``external_ai_consent_required``; there is no silent fallback.

With ``LLM_DOCUMENT_CONTENT_ALLOWED=false`` (a provider whose terms let it use prompts, such as a
free API tier) consent cannot be turned on at all and any stored consent is ignored: answers are
always retrieval-only and planning never carries policy content.

Raw dataset records are never sent to any model (CLAUDE.md §6.7), with or without consent.
Embeddings are computed inside DataPilot (no external processing). A local/private LLM
(``LLM_EXTERNAL=false``) needs no consent.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.models.identity import Workspace
from app.schemas.usage import ExternalAIConsentResponse

logger = logging.getLogger(__name__)

_MANAGERS = frozenset({"owner", "admin"})


async def external_ai_allowed(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext
) -> bool:
    """True when document content may be sent to the configured LLM for this workspace."""
    if not settings.llm_document_content_allowed:
        return False
    if not settings.llm_external:
        return True
    consented = await session.scalar(
        select(Workspace.external_ai_consent_at).where(Workspace.id == ctx.workspace_id)
    )
    return consented is not None


async def require_policy_consent(
    session: AsyncSession,
    settings: Settings,
    ctx: WorkspaceContext,
    *,
    use_policies: bool,
    has_policy_notes: bool,
) -> None:
    if not (use_policies or has_policy_notes):
        return
    if await external_ai_allowed(session, settings, ctx):
        return
    if not settings.llm_document_content_allowed:
        raise AppError(
            "This deployment never sends policy documents or notes to its AI provider. "
            "Plan without policy documents and notes.",
            code="policy_content_not_allowed",
            status_code=403,
        )
    raise AppError(
        f"Policy documents and notes are sent to {settings.llm_provider_label} only after "
        "external AI processing is turned on for this workspace (Account > AI processing). "
        "Turn it on, or plan without policy documents and notes.",
        code="external_ai_consent_required",
        status_code=403,
    )


async def consent_state(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext
) -> ExternalAIConsentResponse:
    workspace = await session.get(Workspace, ctx.workspace_id)
    consented_at = workspace.external_ai_consent_at if workspace else None
    available = settings.llm_document_content_allowed
    if not available:
        enabled = False
    elif settings.llm_external:
        enabled = consented_at is not None
    else:
        enabled = settings.llm_configured
    return ExternalAIConsentResponse(
        external_provider=settings.llm_external,
        provider_label=settings.llm_provider_label if settings.llm_external else None,
        llm_configured=settings.llm_configured,
        consent_available=available,
        enabled=enabled,
        consented_at=consented_at if available else None,
        can_change=available and ctx.role in _MANAGERS,
    )


async def set_consent(
    session: AsyncSession, settings: Settings, ctx: WorkspaceContext, *, enabled: bool
) -> ExternalAIConsentResponse:
    if ctx.role not in _MANAGERS:
        raise AppError(
            "Only workspace owners and admins can change AI processing.",
            code="forbidden",
            status_code=403,
        )
    if enabled and not settings.llm_document_content_allowed:
        raise AppError(
            f"Document content is never sent to {settings.llm_provider_label} on this "
            "deployment, so AI-generated answers cannot be turned on.",
            code="consent_unavailable",
            status_code=409,
        )
    if not settings.llm_external:
        raise AppError(
            "This deployment's AI model runs inside DataPilot; no consent is needed.",
            code="consent_not_applicable",
            status_code=409,
        )
    workspace = await session.get(Workspace, ctx.workspace_id)
    if workspace is None:
        raise AppError("Workspace not found.", code="workspace_not_found", status_code=404)
    workspace.external_ai_consent_at = datetime.now(UTC) if enabled else None
    workspace.external_ai_consent_by = ctx.user_id if enabled else None
    await session.commit()
    logger.info(
        "External AI consent changed",
        extra={"workspace_id": str(ctx.workspace_id), "user_id": str(ctx.user_id), "on": enabled},
    )
    return await consent_state(session, settings, ctx)
