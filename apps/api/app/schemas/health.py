"""Health endpoint response schemas."""

from typing import Literal

from pydantic import BaseModel, Field


class LivenessResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str
    version: str


class DependencyStatus(BaseModel):
    status: Literal["ok", "error"]
    latency_ms: float = Field(description="Wall-clock time spent on the check.")
    error: Literal["timeout", "unavailable"] | None = Field(
        default=None, description="Coarse failure reason. Details are logged server-side only."
    )


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, DependencyStatus]
