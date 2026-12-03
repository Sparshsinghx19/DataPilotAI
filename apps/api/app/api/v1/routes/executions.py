"""Execution endpoints (Milestone 6). Thin handlers: logic lives in services/approvals.py and
services/executions.py. Reads need workspace membership; approving, running, cancelling,
revoking and saving need a writer role. Clients never supply code, paths, images or limits."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Path, Query, Response, status

from app.api.deps import (
    IDEMPOTENCY_HEADER,
    DbSessionDep,
    ObjectStorageDep,
    SettingsDep,
    WorkspaceDep,
    WritableWorkspaceDep,
    rate_limit,
)
from app.schemas.errors import ErrorResponse
from app.schemas.execution import (
    ApprovalRequest,
    ApprovalResponse,
    BindingRequest,
    BindingResponse,
    CapabilitiesResponse,
    EventListResponse,
    ExecutionListResponse,
    ExecutionRequest,
    ExecutionResponse,
    OutputPreviewResponse,
    RejectedPreviewResponse,
    ResolutionRequest,
    ResolutionResponse,
    RevokeRequest,
    SaveDatasetRequest,
    SavedDatasetResponse,
)
from app.services import approvals, executions

router = APIRouter(tags=["executions"])

_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 410, 422, 429, 503)
}
VersionPath = Annotated[int, Path(ge=1, le=1_000_000)]
IdempotencyKey = Annotated[
    str | None,
    Header(alias=IDEMPOTENCY_HEADER, max_length=128, pattern=r"^[A-Za-z0-9._:-]{8,128}$"),
]


def _csv(filename: str, data: bytes) -> Response:
    return Response(
        content=data,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/executions/capabilities",
    response_model=CapabilitiesResponse,
    summary="Runtime capability matrix and sandbox availability",
    responses=_ERRORS,
)
async def capabilities_endpoint(settings: SettingsDep, ctx: WorkspaceDep) -> CapabilitiesResponse:
    return CapabilitiesResponse.model_validate(await executions.capabilities(settings))


# ------------------------------------------------------------------ binding, review, approval


@router.post(
    "/pipelines/{pipeline_id}/versions/{version}/binding",
    response_model=BindingResponse,
    summary="Preview and check a runtime data binding (no data is read)",
    responses=_ERRORS,
)
async def binding_endpoint(
    session: DbSessionDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    version: VersionPath,
    body: BindingRequest,
) -> BindingResponse:
    result = await approvals.binding_preview(
        session, settings, ctx, pipeline_id, version, body.dataset_id
    )
    return BindingResponse.model_validate(result)


@router.post(
    "/pipelines/{pipeline_id}/versions/{version}/review-resolutions",
    response_model=ResolutionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a reviewer's confirmation of one resolvable review finding",
    responses=_ERRORS,
)
async def resolve_endpoint(
    session: DbSessionDep,
    ctx: WritableWorkspaceDep,
    pipeline_id: UUID,
    version: VersionPath,
    body: ResolutionRequest,
) -> ResolutionResponse:
    result = await approvals.resolve_finding(
        session, ctx, pipeline_id, version, body.fingerprint, body.note.strip()
    )
    return ResolutionResponse.model_validate(result)


@router.get(
    "/pipelines/{pipeline_id}/versions/{version}/review-resolutions",
    response_model=list[ResolutionResponse],
    summary="Recorded review resolutions of a version",
    responses=_ERRORS,
)
async def resolutions_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, pipeline_id: UUID, version: VersionPath
) -> list[ResolutionResponse]:
    rows = await approvals.list_resolutions(session, ctx, pipeline_id, version)
    return [ResolutionResponse.model_validate(r) for r in rows]


@router.post(
    "/pipelines/{pipeline_id}/versions/{version}/approvals",
    response_model=ApprovalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Approve one exact execution configuration (ready_for_approval only)",
    dependencies=[rate_limit("execute")],
    responses=_ERRORS,
)
async def approve_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    pipeline_id: UUID,
    version: VersionPath,
    body: ApprovalRequest,
) -> ApprovalResponse:
    result = await approvals.approve(
        session,
        storage,
        settings,
        ctx,
        pipeline_id,
        version,
        target=body.target,
        dataset_id=body.dataset_id,
    )
    return ApprovalResponse.model_validate(result)


@router.get(
    "/pipelines/{pipeline_id}/versions/{version}/approvals",
    response_model=list[ApprovalResponse],
    summary="Approvals of a version with their current validity",
    responses=_ERRORS,
)
async def approvals_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    version: VersionPath,
) -> list[ApprovalResponse]:
    rows = await approvals.list_approvals(session, storage, settings, ctx, pipeline_id, version)
    return [ApprovalResponse.model_validate(r) for r in rows]


@router.get(
    "/approvals/{approval_id}",
    response_model=ApprovalResponse,
    summary="One approval with its current validity",
    responses=_ERRORS,
)
async def approval_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    approval_id: UUID,
) -> ApprovalResponse:
    row = await approvals.approval_or_404(session, ctx, approval_id)
    result = await approvals.approval_body(session, storage, settings, row, user_id=ctx.user_id)
    return ApprovalResponse.model_validate(result)


@router.post(
    "/approvals/{approval_id}/revoke",
    response_model=ApprovalResponse,
    summary="Revoke an approval (existing history is kept)",
    responses=_ERRORS,
)
async def revoke_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    approval_id: UUID,
    body: RevokeRequest,
) -> ApprovalResponse:
    result = await approvals.revoke(
        session, storage, settings, ctx, approval_id, body.reason.strip()
    )
    return ApprovalResponse.model_validate(result)


# --------------------------------------------------------------------------------- executions


@router.post(
    "/executions",
    response_model=ExecutionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a run of an approved configuration",
    dependencies=[rate_limit("execute")],
    responses=_ERRORS,
)
async def create_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    body: ExecutionRequest,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> ExecutionResponse:
    result, created = await executions.create(
        session, storage, settings, ctx, body.approval_id, idempotency_key
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    response.headers["Location"] = f"/api/v1/executions/{result['id']}"
    return ExecutionResponse.model_validate(result)


@router.get(
    "/executions",
    response_model=ExecutionListResponse,
    summary="Execution history (newest first)",
    responses=_ERRORS,
)
async def history_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID | None = None,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ExecutionListResponse:
    result = await executions.history(
        session, ctx, pipeline_id=pipeline_id, offset=offset, limit=limit
    )
    return ExecutionListResponse.model_validate(result)


@router.get(
    "/executions/{execution_id}",
    response_model=ExecutionResponse,
    summary="Execution status, measured metrics and provenance",
    responses=_ERRORS,
)
async def get_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, execution_id: UUID
) -> ExecutionResponse:
    return ExecutionResponse.model_validate(await executions.get(session, ctx, execution_id))


@router.post(
    "/executions/{execution_id}/cancel",
    response_model=ExecutionResponse,
    summary="Cancel a queued or running execution",
    responses=_ERRORS,
)
async def cancel_endpoint(
    session: DbSessionDep, ctx: WritableWorkspaceDep, execution_id: UUID
) -> ExecutionResponse:
    return ExecutionResponse.model_validate(await executions.cancel(session, ctx, execution_id))


@router.get(
    "/executions/{execution_id}/logs",
    response_model=EventListResponse,
    summary="Lifecycle events of an execution (no record values)",
    responses=_ERRORS,
)
async def logs_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    execution_id: UUID,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> EventListResponse:
    result = await executions.logs(session, ctx, execution_id, offset, limit)
    return EventListResponse.model_validate(result)


@router.get(
    "/executions/{execution_id}/output",
    response_model=OutputPreviewResponse,
    summary="Preview the published output",
    responses=_ERRORS,
)
async def output_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    ctx: WorkspaceDep,
    execution_id: UUID,
    offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> OutputPreviewResponse:
    result = await executions.output_preview(session, storage, ctx, execution_id, offset, limit)
    return OutputPreviewResponse.model_validate(result)


@router.get(
    "/executions/{execution_id}/output/download",
    summary="Download the output CSV",
    responses={**_ERRORS, 200: {"content": {"text/csv": {}}}},
)
async def output_download_endpoint(
    session: DbSessionDep, storage: ObjectStorageDep, ctx: WorkspaceDep, execution_id: UUID
) -> Response:
    return _csv(*await executions.download(session, storage, ctx, execution_id, "output"))


@router.get(
    "/executions/{execution_id}/rejected",
    response_model=RejectedPreviewResponse,
    summary="Preview rejected records (filter by reason or step)",
    responses=_ERRORS,
)
async def rejected_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    ctx: WorkspaceDep,
    execution_id: UUID,
    offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    reason: Annotated[str | None, Query(max_length=300)] = None,
    step: Annotated[str | None, Query(max_length=64)] = None,
) -> RejectedPreviewResponse:
    result = await executions.rejected_preview(
        session, storage, ctx, execution_id, offset=offset, limit=limit, reason=reason, step=step
    )
    return RejectedPreviewResponse.model_validate(result)


@router.get(
    "/executions/{execution_id}/rejected/download",
    summary="Download rejected records (CSV)",
    responses={**_ERRORS, 200: {"content": {"text/csv": {}}}},
)
async def rejected_download_endpoint(
    session: DbSessionDep, storage: ObjectStorageDep, ctx: WorkspaceDep, execution_id: UUID
) -> Response:
    return _csv(*await executions.download(session, storage, ctx, execution_id, "rejected"))


@router.post(
    "/executions/{execution_id}/save-dataset",
    response_model=SavedDatasetResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save the output as a new workspace dataset (idempotent)",
    dependencies=[rate_limit("upload")],
    responses=_ERRORS,
)
async def save_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    execution_id: UUID,
    body: SaveDatasetRequest,
    response: Response,
) -> SavedDatasetResponse:
    result, created = await executions.save_as_dataset(
        session, storage, settings, ctx, execution_id, body.name
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return SavedDatasetResponse.model_validate(result)
