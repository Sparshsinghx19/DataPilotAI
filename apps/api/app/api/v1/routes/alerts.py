"""Alert and monitoring-rule endpoints (Milestone 7). Reads need membership; acknowledging,
resolving and managing rules need a writer role."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from app.api.deps import DbSessionDep, SettingsDep, WorkspaceDep, WritableWorkspaceDep
from app.operations import alerts, rules
from app.schemas.errors import ErrorResponse
from app.schemas.operations import (
    AlertCountsResponse,
    AlertListResponse,
    AlertResponse,
    ResolveAlertRequest,
    RuleRequest,
    RuleResponse,
    RuleUpdateRequest,
    Severity,
)

router = APIRouter(tags=["alerts"])
_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 429)
}


@router.get(
    "/alerts",
    response_model=AlertListResponse,
    summary="Alerts (newest activity first)",
    responses=_ERRORS,
)
async def list_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    status_filter: Annotated[
        Literal["open", "acknowledged", "resolved", "unresolved"] | None, Query(alias="status")
    ] = None,
    severity: Severity | None = None,
    category: Annotated[str | None, Query(max_length=48, pattern=r"^[a-z_]+$")] = None,
    pipeline_id: UUID | None = None,
    schedule_id: UUID | None = None,
    execution_id: UUID | None = None,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AlertListResponse:
    result = await alerts.list_alerts(
        session,
        ctx,
        status=status_filter,
        severity=severity,
        category=category,
        pipeline_id=pipeline_id,
        schedule_id=schedule_id,
        execution_id=execution_id,
        offset=offset,
        limit=limit,
    )
    return AlertListResponse.model_validate(result)


@router.get(
    "/alerts/counts",
    response_model=AlertCountsResponse,
    summary="Unresolved alert counts",
    responses=_ERRORS,
)
async def counts_endpoint(session: DbSessionDep, ctx: WorkspaceDep) -> AlertCountsResponse:
    return AlertCountsResponse.model_validate(await alerts.counts(session, ctx))


@router.get(
    "/alerts/{alert_id}", response_model=AlertResponse, summary="One alert", responses=_ERRORS
)
async def get_endpoint(session: DbSessionDep, ctx: WorkspaceDep, alert_id: UUID) -> AlertResponse:
    return AlertResponse.model_validate(await alerts.get(session, ctx, alert_id))


@router.post(
    "/alerts/{alert_id}/acknowledge",
    response_model=AlertResponse,
    summary="Acknowledge (someone is investigating; the cause is not fixed)",
    responses=_ERRORS,
)
async def acknowledge_endpoint(
    session: DbSessionDep, ctx: WritableWorkspaceDep, alert_id: UUID
) -> AlertResponse:
    return AlertResponse.model_validate(await alerts.acknowledge(session, ctx, alert_id))


@router.post(
    "/alerts/{alert_id}/resolve",
    response_model=AlertResponse,
    summary="Resolve with a reason",
    responses=_ERRORS,
)
async def resolve_endpoint(
    session: DbSessionDep, ctx: WritableWorkspaceDep, alert_id: UUID, body: ResolveAlertRequest
) -> AlertResponse:
    result = await alerts.resolve(session, ctx, alert_id, body.reason.strip())
    return AlertResponse.model_validate(result)


@router.get(
    "/monitoring-rules",
    response_model=list[RuleResponse],
    summary="Monitoring rules",
    responses=_ERRORS,
)
async def rules_endpoint(session: DbSessionDep, ctx: WorkspaceDep) -> list[RuleResponse]:
    return [RuleResponse.model_validate(r) for r in await rules.list_rules(session, ctx)]


@router.post(
    "/monitoring-rules",
    response_model=RuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a monitoring rule (alerts only; never changes pipeline behaviour)",
    responses=_ERRORS,
)
async def create_rule_endpoint(
    session: DbSessionDep, settings: SettingsDep, ctx: WritableWorkspaceDep, body: RuleRequest
) -> RuleResponse:
    return RuleResponse.model_validate(
        await rules.create(session, settings, ctx, body.model_dump())
    )


@router.patch(
    "/monitoring-rules/{rule_id}",
    response_model=RuleResponse,
    summary="Update a monitoring rule",
    responses=_ERRORS,
)
async def update_rule_endpoint(
    session: DbSessionDep, ctx: WritableWorkspaceDep, rule_id: UUID, body: RuleUpdateRequest
) -> RuleResponse:
    result = await rules.update(session, ctx, rule_id, body.model_dump())
    return RuleResponse.model_validate(result)


@router.delete(
    "/monitoring-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a monitoring rule (its past alerts are kept)",
    responses=_ERRORS,
)
async def delete_rule_endpoint(
    session: DbSessionDep, ctx: WritableWorkspaceDep, rule_id: UUID
) -> Response:
    await rules.delete(session, ctx, rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
