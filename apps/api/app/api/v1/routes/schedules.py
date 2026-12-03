"""Schedule endpoints (Milestone 7). Thin handlers over app/operations/schedules.py. Reads need
workspace membership; creating, editing, re-authorizing, pausing and running need a writer role.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.api.deps import (
    DbSessionDep,
    ObjectStorageDep,
    SettingsDep,
    WorkspaceDep,
    WritableWorkspaceDep,
    rate_limit,
)
from app.operations import schedules
from app.schemas.errors import ErrorResponse
from app.schemas.operations import (
    AttachApprovalRequest,
    OccurrenceListResponse,
    OccurrenceResponse,
    ScheduleActionRequest,
    ScheduleCreateRequest,
    ScheduleListResponse,
    SchedulePreviewRequest,
    SchedulePreviewResponse,
    ScheduleResponse,
    ScheduleState,
    ScheduleUpdateRequest,
)

router = APIRouter(tags=["schedules"])
_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 429, 503)
}


@router.post(
    "/schedules/preview",
    response_model=SchedulePreviewResponse,
    summary="Upcoming occurrences of a timing, and which an approval covers",
    responses=_ERRORS,
)
async def preview_endpoint(
    session: DbSessionDep, settings: SettingsDep, ctx: WorkspaceDep, body: SchedulePreviewRequest
) -> SchedulePreviewResponse:
    payload = body.model_dump(exclude={"approval_id", "count"})
    result = await schedules.preview(session, settings, ctx, payload, body.approval_id, body.count)
    return SchedulePreviewResponse.model_validate(result)


@router.post(
    "/schedules",
    response_model=ScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Schedule runs of one currently valid approval",
    dependencies=[rate_limit("execute")],
    responses=_ERRORS,
)
async def create_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    body: ScheduleCreateRequest,
) -> ScheduleResponse:
    result = await schedules.create(session, storage, settings, ctx, body.model_dump())
    return ScheduleResponse.model_validate(result)


@router.get(
    "/schedules",
    response_model=ScheduleListResponse,
    summary="Schedules of the workspace (archived ones only when filtered)",
    responses=_ERRORS,
)
async def list_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID | None = None,
    state: ScheduleState | None = None,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> ScheduleListResponse:
    result = await schedules.list_schedules(
        session, ctx, pipeline_id=pipeline_id, state=state, offset=offset, limit=limit
    )
    return ScheduleListResponse.model_validate(result)


@router.get(
    "/schedules/{schedule_id}",
    response_model=ScheduleResponse,
    summary="One schedule with its next occurrences",
    responses=_ERRORS,
)
async def get_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, schedule_id: UUID
) -> ScheduleResponse:
    return ScheduleResponse.model_validate(await schedules.get(session, ctx, schedule_id))


@router.patch(
    "/schedules/{schedule_id}",
    response_model=ScheduleResponse,
    summary="Change a schedule's name, timing or misfire policy",
    responses=_ERRORS,
)
async def update_endpoint(
    session: DbSessionDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    schedule_id: UUID,
    body: ScheduleUpdateRequest,
) -> ScheduleResponse:
    payload = {
        "name": body.name,
        "misfire_policy": body.misfire_policy,
        **(body.timing.model_dump() if body.timing else {}),
    }
    result = await schedules.update(session, settings, ctx, schedule_id, payload)
    return ScheduleResponse.model_validate(result)


@router.post(
    "/schedules/{schedule_id}/approval",
    response_model=ScheduleResponse,
    summary="Attach a fresh approval (re-authorization; resume separately)",
    responses=_ERRORS,
)
async def attach_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    schedule_id: UUID,
    body: AttachApprovalRequest,
) -> ScheduleResponse:
    result = await schedules.attach_approval(
        session, storage, settings, ctx, schedule_id, body.approval_id
    )
    return ScheduleResponse.model_validate(result)


@router.post(
    "/schedules/{schedule_id}/state",
    response_model=ScheduleResponse,
    summary="Pause, resume, disable or archive a schedule",
    responses=_ERRORS,
)
async def state_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    schedule_id: UUID,
    body: ScheduleActionRequest,
) -> ScheduleResponse:
    result = await schedules.set_state(session, storage, settings, ctx, schedule_id, body.action)
    return ScheduleResponse.model_validate(result)


@router.post(
    "/schedules/{schedule_id}/run",
    response_model=OccurrenceResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run a schedule now (same authorization checks as a scheduled occurrence)",
    dependencies=[rate_limit("execute")],
    responses=_ERRORS,
)
async def run_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    schedule_id: UUID,
) -> OccurrenceResponse:
    result = await schedules.run_now(session, storage, settings, ctx, schedule_id)
    return OccurrenceResponse.model_validate(result)


@router.get(
    "/schedules/{schedule_id}/occurrences",
    response_model=OccurrenceListResponse,
    summary="Occurrence history (submitted, skipped, blocked, missed)",
    responses=_ERRORS,
)
async def occurrences_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    schedule_id: UUID,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> OccurrenceListResponse:
    result = await schedules.list_occurrences(session, ctx, schedule_id, offset, limit)
    return OccurrenceListResponse.model_validate(result)
