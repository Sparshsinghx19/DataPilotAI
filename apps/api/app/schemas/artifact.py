"""Compiled artifact API contract (Milestone 4)."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

CompileTarget = Literal["pandas", "sql", "pyspark", "yaml"]


class CompileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: CompileTarget


class ArtifactFile(BaseModel):
    path: str
    language: str
    sha256: str
    bytes: int
    content: str | None = None


class ArtifactSummary(BaseModel):
    id: UUID
    pipeline_id: UUID
    version: int
    target: CompileTarget
    compiler_version: str
    spec_hash: str
    status: Literal["compiled", "review_required"]
    requires_review: bool
    package_sha256: str
    package_bytes: int
    package_available: bool
    created_at: datetime


class ArtifactDetail(ArtifactSummary):
    files: list[ArtifactFile]
    warnings: list[str]
    manifest: dict[str, Any]


class TargetSupport(BaseModel):
    target: CompileTarget
    label: str
    verification: str
    supported: bool
    issues: list[dict[str, str]]
    artifact_id: UUID | None


class VersionArtifactsResponse(BaseModel):
    compiler_version: str
    requires_review: bool
    source_kind: str
    targets: list[TargetSupport]
    items: list[ArtifactSummary]
