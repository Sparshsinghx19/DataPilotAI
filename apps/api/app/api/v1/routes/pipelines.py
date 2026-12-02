"""Pipeline planning endpoints (Milestone 3). Writes need a writer role (viewers get 403);
every read and write is scoped to the active workspace (foreign ids are 404)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import (
    DbSessionDep,
    KnowledgeRuntimeDep,
    ObjectStorageDep,
    SettingsDep,
    WorkspaceDep,
    WritableWorkspaceDep,
    rate_limit,
)
from app.compiler.analysis import CAPABILITIES
from app.schemas.artifact import ArtifactDetail, CompileRequest, VersionArtifactsResponse
from app.schemas.errors import ErrorResponse
from app.schemas.pipeline import (
    ContextPreviewRequest,
    ContextPreviewResponse,
    IntelligenceResponse,
    PipelineDetailResponse,
    PipelineListResponse,
    PipelineVersionResponse,
    PlanningProviderResponse,
    PlanRequest,
    PlanResponse,
    RecommendationsRequest,
    ReviseRequest,
    VersionListResponse,
)
from app.schemas.validation import ValidationHistoryResponse, ValidationReportResponse
from app.services import artifacts, validation
from app.services import pipelines as service

router = APIRouter(prefix="/pipelines", tags=["pipelines"])

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    502: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
    504: {"model": ErrorResponse},
}


@router.post(
    "/plan",
    response_model=PlanResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Plan a new pipeline from a natural-language requirement",
    dependencies=[rate_limit("ai")],
    responses=_ERRORS,
)
async def plan_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    storage: ObjectStorageDep,
    body: PlanRequest,
) -> PlanResponse:
    return await service.create_plan(session, runtime, settings, ctx, body, storage)


@router.post(
    "/recommendations",
    response_model=IntelligenceResponse,
    summary="Evidence-backed data findings and recommendations for a planning source (M4.1)",
    responses=_ERRORS,
)
async def recommendations_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    body: RecommendationsRequest,
) -> IntelligenceResponse:
    return await service.source_intelligence(session, storage, settings, ctx, body)


@router.get(
    "/planning-provider",
    response_model=PlanningProviderResponse,
    summary="Which model provider planning uses (disclosed before any inference)",
    responses=_ERRORS,
)
async def provider_endpoint(
    runtime: KnowledgeRuntimeDep, settings: SettingsDep, ctx: WorkspaceDep
) -> PlanningProviderResponse:
    return service.provider_info(runtime, settings)


@router.post(
    "/context-preview",
    response_model=ContextPreviewResponse,
    summary="Validate a planning source and preview exactly what the model would receive",
    responses=_ERRORS,
)
async def context_preview_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    settings: SettingsDep,
    ctx: WorkspaceDep,
    body: ContextPreviewRequest,
) -> ContextPreviewResponse:
    return await service.preview_context(session, runtime, settings, ctx, body)


@router.get(
    "/compiler",
    summary="Compiler version and target/operation capability matrix",
    responses=_ERRORS,
)
async def compiler_endpoint(ctx: WorkspaceDep) -> dict[str, Any]:
    return CAPABILITIES


@router.get("", response_model=PipelineListResponse, summary="List pipelines", responses=_ERRORS)
async def list_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> PipelineListResponse:
    return await service.list_pipelines(session, ctx, limit=limit, offset=offset)


@router.get(
    "/{pipeline_id}",
    response_model=PipelineDetailResponse,
    summary="Get a pipeline and its latest version",
    responses=_ERRORS,
)
async def get_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, pipeline_id: UUID
) -> PipelineDetailResponse:
    return await service.get_pipeline(session, ctx, pipeline_id)


@router.post(
    "/{pipeline_id}/versions",
    response_model=PlanResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Revise or regenerate a plan as a new immutable version",
    dependencies=[rate_limit("ai")],
    responses=_ERRORS,
)
async def revise_endpoint(
    session: DbSessionDep,
    runtime: KnowledgeRuntimeDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    pipeline_id: UUID,
    storage: ObjectStorageDep,
    body: ReviseRequest,
) -> PlanResponse:
    return await service.revise_plan(session, runtime, settings, ctx, pipeline_id, body, storage)


@router.get(
    "/{pipeline_id}/versions",
    response_model=VersionListResponse,
    summary="Version history (newest first)",
    responses=_ERRORS,
)
async def versions_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, pipeline_id: UUID
) -> VersionListResponse:
    return await service.list_versions(session, ctx, pipeline_id)


@router.get(
    "/{pipeline_id}/versions/{version}/artifacts",
    response_model=VersionArtifactsResponse,
    summary="Compilation targets supported by this version, and its stored artifacts",
    responses=_ERRORS,
)
async def version_artifacts_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    version: Annotated[int, Path(ge=1, le=1_000_000)],
) -> VersionArtifactsResponse:
    return await artifacts.version_artifacts(session, ctx, pipeline_id, version)


@router.post(
    "/{pipeline_id}/versions/{version}/artifacts",
    response_model=ArtifactDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Compile a valid plan version to a target (idempotent per version/target/compiler)",
    dependencies=[rate_limit("upload")],
    responses=_ERRORS,
)
async def compile_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    pipeline_id: UUID,
    version: Annotated[int, Path(ge=1, le=1_000_000)],
    body: CompileRequest,
    response: Response,
) -> ArtifactDetail:
    detail, created = await artifacts.compile_version(
        session, storage, settings, ctx, pipeline_id, version, body.target
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return detail


@router.get(
    "/{pipeline_id}/artifacts/{artifact_id}",
    response_model=ArtifactDetail,
    summary="Get a compiled artifact with its generated files",
    responses=_ERRORS,
)
async def artifact_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    artifact_id: UUID,
) -> ArtifactDetail:
    return await artifacts.artifact_detail(session, storage, ctx, pipeline_id, artifact_id)


@router.delete(
    "/{pipeline_id}/artifacts/{artifact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a compiled artifact and its stored package (the plan version is kept)",
    responses=_ERRORS,
)
async def delete_artifact_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    ctx: WritableWorkspaceDep,
    pipeline_id: UUID,
    artifact_id: UUID,
) -> Response:
    await artifacts.delete_artifact(session, storage, ctx, pipeline_id, artifact_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{pipeline_id}/artifacts/{artifact_id}/package",
    summary="Download the portable package (zip); refused for review-required versions",
    responses={**_ERRORS, 200: {"content": {"application/zip": {}}}},
)
async def package_endpoint(
    session: DbSessionDep,
    storage: ObjectStorageDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    artifact_id: UUID,
) -> Response:
    filename, data = await artifacts.artifact_package(
        session, storage, ctx, pipeline_id, artifact_id
    )
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/{pipeline_id}/versions/{version}",
    response_model=PipelineVersionResponse,
    summary="Get one version",
    responses=_ERRORS,
)
async def version_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    version: Annotated[int, Path(ge=1, le=1_000_000)],
) -> PipelineVersionResponse:
    return await service.get_version(session, ctx, pipeline_id, version)


# ------------------------------------------------------------------ validation (Milestone 5)


@router.post(
    "/{pipeline_id}/versions/{version}/validation",
    response_model=ValidationReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Validate a plan version and assess execution readiness (no model call)",
    dependencies=[rate_limit("upload")],
    responses=_ERRORS,
)
async def validate_endpoint(
    session: DbSessionDep,
    settings: SettingsDep,
    ctx: WritableWorkspaceDep,
    pipeline_id: UUID,
    version: Annotated[int, Path(ge=1, le=1_000_000)],
    response: Response,
    refresh: bool = False,
) -> ValidationReportResponse:
    body, created = await validation.validate_version(
        session, settings, ctx, pipeline_id, version, refresh=refresh
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return ValidationReportResponse.model_validate(body)


@router.get(
    "/{pipeline_id}/versions/{version}/validation",
    response_model=ValidationReportResponse,
    summary="Latest validation report of a version (with staleness)",
    responses=_ERRORS,
)
async def validation_endpoint(
    session: DbSessionDep,
    ctx: WorkspaceDep,
    pipeline_id: UUID,
    version: Annotated[int, Path(ge=1, le=1_000_000)],
) -> ValidationReportResponse:
    body = await validation.latest_report(session, ctx, pipeline_id, version)
    return ValidationReportResponse.model_validate(body)


@router.get(
    "/{pipeline_id}/validations",
    response_model=ValidationHistoryResponse,
    summary="Validation history of a pipeline",
    responses=_ERRORS,
)
async def validation_history_endpoint(
    session: DbSessionDep, ctx: WorkspaceDep, pipeline_id: UUID
) -> ValidationHistoryResponse:
    items = await validation.history(session, ctx, pipeline_id)
    return ValidationHistoryResponse.model_validate({"items": items})
