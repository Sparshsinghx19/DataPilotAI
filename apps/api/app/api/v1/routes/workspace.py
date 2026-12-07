"""Active-workspace endpoints (usage and quotas)."""

from fastapi import APIRouter

from app.api.deps import DbSessionDep, SettingsDep, WorkspaceDep
from app.schemas.usage import (
    ExternalAIConsentRequest,
    ExternalAIConsentResponse,
    WorkspaceUsageResponse,
)
from app.services import ai_consent, quotas

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.get(
    "/usage",
    response_model=WorkspaceUsageResponse,
    summary="Storage, item counts, AI usage and limits for the active workspace",
)
async def usage_endpoint(
    session: DbSessionDep, settings: SettingsDep, ctx: WorkspaceDep
) -> WorkspaceUsageResponse:
    report = await quotas.usage_report(session, settings, ctx.workspace_id)
    await session.commit()  # persists any expired AI reservations
    return report


@router.get(
    "/ai-consent",
    response_model=ExternalAIConsentResponse,
    summary="External AI processing state for the active workspace",
)
async def ai_consent_endpoint(
    session: DbSessionDep, settings: SettingsDep, ctx: WorkspaceDep
) -> ExternalAIConsentResponse:
    return await ai_consent.consent_state(session, settings, ctx)


@router.put(
    "/ai-consent",
    response_model=ExternalAIConsentResponse,
    summary="Turn external AI processing on or off (owners and admins; takes effect at once)",
)
async def set_ai_consent_endpoint(
    body: ExternalAIConsentRequest, session: DbSessionDep, settings: SettingsDep, ctx: WorkspaceDep
) -> ExternalAIConsentResponse:
    return await ai_consent.set_consent(session, settings, ctx, enabled=body.enabled)
