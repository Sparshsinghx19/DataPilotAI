"""Active-workspace endpoints (usage and quotas)."""

from fastapi import APIRouter

from app.api.deps import DbSessionDep, SettingsDep, WorkspaceDep
from app.schemas.usage import WorkspaceUsageResponse
from app.services import quotas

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
