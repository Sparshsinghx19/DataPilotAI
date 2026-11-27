"""Liveness and readiness probes.

- ``/health/live``: the process is up and serving requests. Never checks dependencies,
  so an outage in PostgreSQL or Redis does not cause orchestrators to restart the API.
- ``/health/ready``: the API can do useful work. Checks PostgreSQL and Redis and returns
  503 when any dependency is unavailable.
"""

from fastapi import APIRouter, Response, status

from app import __version__
from app.api.deps import ReadinessChecksDep, SettingsDep
from app.schemas.health import LivenessResponse, ReadinessResponse
from app.services.health import evaluate_readiness

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=LivenessResponse, summary="Liveness probe")
async def live(settings: SettingsDep) -> LivenessResponse:
    return LivenessResponse(service=settings.app_name, version=__version__)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def ready(
    response: Response, settings: SettingsDep, checks: ReadinessChecksDep
) -> ReadinessResponse:
    report = await evaluate_readiness(checks, timeout_s=settings.health_check_timeout_seconds)
    if report.status != "ready":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report
