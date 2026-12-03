"""Operations endpoints (Milestone 7): monitoring, analytics, health, recovery, lineage,
quality. Thin handlers over app/operations/. Reads need membership; retrying needs a writer
role. Every query is workspace-scoped and bounded."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Response, status

from app.api.deps import (
    IDEMPOTENCY_HEADER,
    DbSessionDep,
    ObjectStorageDep,
    SettingsDep,
    WorkspaceDep,
    WritableWorkspaceDep,
    rate_limit,
)
from app.operations import analytics, health, lineage, quality, recovery
from app.schemas.errors import ErrorResponse
from app.schemas.execution import ExecutionResponse, ExecutionStatus
from app.schemas.operations import (
    ActivityResponse,
    HealthResponse,
    HistoryResponse,
    OverviewResponse,
    PerformanceResponse,
    PipelineHealth,
    RetryEligibilityResponse,
)

router = APIRouter(prefix="/operations", tags=["operations"])
_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 429, 503)
}
Start = Annotated[datetime | None, Query(description="Range start (ISO 8601); default 7 days ago")]
End = Annotated[datetime | None, Query(description="Range end (ISO 8601); default now")]
IdempotencyKey = Annotated[
    str | None,
    Header(alias=IDEMPOTENCY_HEADER, max_length=128, pattern=r"^[A-Za-z0-9._:-]{8,128}$"),
]


@router.get(
    "/overview",
    response_model=OverviewResponse,
    summary="Workspace execution metrics for a range",
    responses=_ERRORS,
)
async def overview_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, start: Start = None, end: End = None
) -> OverviewResponse:
    s, e = analytics.window(start, end)
    return OverviewResponse.model_validate(await analytics.overview(session, ctx, s, e))


@router.get(
    "/activity",
    response_model=ActivityResponse,
    summary="Runs per time bucket by outcome",
    responses=_ERRORS,
)
async def activity_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, start: Start = None, end: End = None
) -> ActivityResponse:
    s, e = analytics.window(start, end)
    return ActivityResponse.model_validate(await analytics.activity(session, ctx, s, e))


@router.get(
    "/pipeline-health",
    response_model=list[PipelineHealth],
    summary="Per-pipeline run outcomes for a range",
    responses=_ERRORS,
)
async def pipeline_health_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, start: Start = None, end: End = None
) -> list[PipelineHealth]:
    s, e = analytics.window(start, end)
    return [
        PipelineHealth.model_validate(p)
        for p in await analytics.pipeline_health(session, ctx, s, e)
    ]


@router.get(
    "/executions",
    response_model=HistoryResponse,
    summary="Workspace execution history (filter, sort, page)",
    responses=_ERRORS,
)
async def history_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    status_filter: Annotated[
        list[ExecutionStatus] | None, Query(alias="status", max_length=9)
    ] = None,
    pipeline_id: UUID | None = None,
    dataset_id: UUID | None = None,
    schedule_id: UUID | None = None,
    version: Annotated[int | None, Query(ge=1, le=1_000_000)] = None,
    trigger: Literal["manual", "scheduled", "retry"] | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    start: Start = None,
    end: End = None,
    sort: Literal[
        "created_at", "finished_at", "duration_ms", "input_rows", "rejected_rows", "status"
    ] = "created_at",
    order: Literal["asc", "desc"] = "desc",
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> HistoryResponse:
    result = await analytics.history(
        session,
        ctx,
        {
            "statuses": status_filter,
            "pipeline_id": pipeline_id,
            "dataset_id": dataset_id,
            "schedule_id": schedule_id,
            "version": version,
            "trigger": trigger,
            "q": q,
            "start": start,
            "end": end,
        },
        sort=sort,
        descending=order == "desc",
        offset=offset,
        limit=limit,
    )
    return HistoryResponse.model_validate(result)


@router.get(
    "/performance",
    response_model=PerformanceResponse,
    summary="Stage timings, throughput and limits",
    responses=_ERRORS,
)
async def performance_endpoint(
    session: DbSessionDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    start: Start = None,
    end: End = None,
) -> PerformanceResponse:
    s, e = analytics.window(start, end)
    return PerformanceResponse.model_validate(
        await analytics.performance(session, settings, ctx, s, e)
    )


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Operational status (no infrastructure details)",
    responses=_ERRORS,
)
async def health_endpoint(
    session: DbSessionDep, settings: SettingsDep, ctx: WorkspaceDep
) -> HealthResponse:
    return HealthResponse.model_validate(await health.status(session, settings, ctx))


@router.get(
    "/executions/{execution_id}/retry",
    response_model=RetryEligibilityResponse,
    summary="Whether a run may be retried, why, and its attempt history",
    responses=_ERRORS,
)
async def eligibility_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    execution_id: UUID,
) -> RetryEligibilityResponse:
    result = await recovery.eligibility(session, storage, settings, ctx, execution_id)
    return RetryEligibilityResponse.model_validate(result)


@router.post(
    "/executions/{execution_id}/retry",
    response_model=ExecutionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a new run of the same approval (eligible failures only)",
    dependencies=[rate_limit("execute")],
    responses=_ERRORS,
)
async def retry_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    execution_id: UUID,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> ExecutionResponse:
    result, created = await recovery.retry(
        session, storage, settings, ctx, execution_id, idempotency_key
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return ExecutionResponse.model_validate(result)


# ----------------------------------------------------------------------------------- lineage


@router.get(
    "/lineage",
    summary="Provenance graph around a dataset, version, pipeline, run or schedule",
    responses=_ERRORS,
)
async def lineage_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    kind: Literal["dataset", "version", "pipeline", "execution", "schedule"],
    resource_id: Annotated[UUID, Query(alias="id")],
    direction: Literal["upstream", "downstream", "both"] = "both",
    depth: Annotated[int, Query(ge=1, le=lineage.MAX_DEPTH)] = 4,
    fanout: Annotated[int, Query(ge=1, le=25)] = 10,
) -> dict[str, Any]:
    return await lineage.graph(
        session,
        ctx,
        kind=kind,
        resource_id=resource_id,
        direction=direction,
        depth=depth,
        fanout=fanout,
    )


@router.get(
    "/lineage/columns",
    summary="Planned column lineage of a version and observed output schema",
    responses=_ERRORS,
)
async def column_lineage_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    version: Annotated[int, Query(ge=1, le=1_000_000)],
    execution_id: UUID | None = None,
) -> dict[str, Any]:
    return await lineage.columns(
        session, ctx, pipeline_id=pipeline_id, version=version, execution_id=execution_id
    )


# ----------------------------------------------------------------------------------- quality


@router.get(
    "/quality",
    summary="Measured quality history (bounded points, labelled series)",
    responses=_ERRORS,
)
async def quality_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID | None = None,
    dataset_id: UUID | None = None,
    version: Annotated[int | None, Query(ge=1, le=1_000_000)] = None,
    start: Start = None,
    end: End = None,
) -> dict[str, Any]:
    s, e = analytics.window(start, end, default_days=30)
    return await quality.trend(
        session,
        ctx,
        pipeline_id=pipeline_id,
        dataset_id=dataset_id,
        version=version,
        start=s,
        end=e,
    )


@router.get(
    "/schema-changes", summary="Input schema changes between consecutive runs", responses=_ERRORS
)
async def schema_changes_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, pipeline_id: UUID | None = None
) -> list[dict[str, Any]]:
    return await quality.recent_schema_changes(session, ctx, pipeline_id=pipeline_id)


@router.get(
    "/schema-compare",
    summary="Compare a dataset's schema with another dataset or a plan",
    responses=_ERRORS,
)
async def schema_compare_endpoint(
    session: DbSessionDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    dataset_id: UUID,
    against_dataset_id: UUID | None = None,
    pipeline_id: UUID | None = None,
    version: Annotated[int | None, Query(ge=1, le=1_000_000)] = None,
) -> dict[str, Any]:
    return await quality.schema_compare(
        session,
        settings,
        ctx,
        dataset_id=dataset_id,
        against_dataset_id=against_dataset_id,
        pipeline_id=pipeline_id,
        version=version,
    )


@router.get(
    "/schedules/{schedule_id}/candidates",
    summary="Newer datasets the schedule's plan could run on (each needs its own approval)",
    responses=_ERRORS,
)
async def candidates_endpoint(
    session: DbSessionDep, settings: SettingsDep, ctx: WorkspaceDep, schedule_id: UUID
) -> dict[str, Any]:
    return await quality.candidates(session, settings, ctx, schedule_id)
