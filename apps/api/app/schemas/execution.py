"""Execution API contract (Milestone 6, docs/api-specification.md)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ExecutionStatus = Literal[
    "queued",
    "preparing",
    "running",
    "cancelling",
    "succeeded",
    "succeeded_with_warnings",
    "failed",
    "cancelled",
    "timed_out",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BindingRequest(_Strict):
    dataset_id: UUID


class ResolutionRequest(_Strict):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(min_length=3, max_length=1000)


class ApprovalRequest(_Strict):
    target: Literal["pandas", "sql", "pyspark", "yaml"]
    dataset_id: UUID
    confirm: Literal[True] = Field(
        description="The approver confirms the exact configuration shown (version, artifact, "
        "dataset, limits and failure policy)."
    )


class RevokeRequest(_Strict):
    reason: str = Field(min_length=3, max_length=500)


class ExecutionRequest(_Strict):
    approval_id: UUID


class SaveDatasetRequest(_Strict):
    name: str | None = Field(
        default=None, max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.()-]{0,119}$"
    )


class BindingFinding(BaseModel):
    severity: str
    code: str
    message: str


class BindingResponse(BaseModel):
    dataset_id: str
    dataset_name: str
    dataset_checksum: str
    dataset_rows: int | None
    dataset_bytes: int
    source_kind: str
    expected: list[dict[str, Any]]
    actual: list[dict[str, Any]]
    matched: list[str]
    missing: list[str]
    additional: list[str]
    order_matches: bool
    types: list[dict[str, str]]
    findings: list[BindingFinding]
    compatible: bool


class ResolutionResponse(BaseModel):
    id: UUID
    version: int
    code: str
    path: str
    fingerprint: str
    decision: str
    note: str
    evidence: dict[str, Any]
    reviewer_user_id: UUID | None
    validation_report_id: UUID | None
    created_at: datetime


class ApprovalResponse(BaseModel):
    id: UUID
    pipeline_id: UUID
    version: int
    target: str
    state: Literal["valid", "invalid", "revoked", "expired"]
    invalid_reasons: list[str]
    spec_hash: str
    artifact_id: UUID | None
    package_sha256: str
    compiler_version: str
    validator_version: str
    validation_report_id: UUID | None
    report_sha256: str
    policy_context_hash: str
    dataset_id: UUID | None
    dataset_checksum: str
    binding: dict[str, Any]
    limits: dict[str, Any]
    failure_policy: dict[str, Any]
    approved_by_user_id: UUID | None
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    revoked_by_user_id: UUID | None
    revocation_reason: str | None


class ExecutionResponse(BaseModel):
    id: UUID
    pipeline_id: UUID
    version: int
    approval_id: UUID
    artifact_id: UUID | None
    dataset_id: UUID | None
    target: str
    backend: str
    status: ExecutionStatus
    terminal: bool
    attempts: int
    worker_id: str | None
    runner_image: str | None
    created_at: datetime
    enqueued_at: datetime | None
    started_at: datetime | None
    heartbeat_at: datetime | None
    finished_at: datetime | None
    duration_ms: float | None
    failure_code: str | None
    failure_reason: str | None
    metrics: dict[str, Any]
    warnings: list[dict[str, Any]]
    has_output: bool
    has_rejected: bool
    output_bytes: int | None
    output_sha256: str | None
    rejected_bytes: int | None
    outputs_purged_at: datetime | None
    saved_dataset_id: UUID | None
    requested_by_user_id: UUID | None
    trigger: Literal["manual", "scheduled", "retry"] = "manual"
    schedule_id: UUID | None = None
    occurrence_id: UUID | None = None
    retry_of_execution_id: UUID | None = None
    next_attempt_at: datetime | None = None


class ExecutionListResponse(BaseModel):
    items: list[ExecutionResponse]
    total: int
    offset: int
    limit: int


class EventListResponse(BaseModel):
    items: list[dict[str, Any]]
    total: int
    offset: int
    limit: int


class OutputPreviewResponse(BaseModel):
    columns: list[str]
    rows: list[list[str]]
    offset: int
    limit: int
    total: int | None


class RejectedRecord(BaseModel):
    input_row: int
    step_id: str
    column: str | None
    reason: str
    category: str
    record: dict[str, Any]


class RejectedPreviewResponse(BaseModel):
    items: list[RejectedRecord]
    total: int
    offset: int
    limit: int
    reasons: list[dict[str, Any]]
    failure_policy: dict[str, Any] | None


class SavedDatasetResponse(BaseModel):
    dataset_id: UUID
    execution_id: UUID


class CapabilitiesResponse(BaseModel):
    sandbox: dict[str, Any]
    targets: dict[str, dict[str, Any]]
    limits: dict[str, Any]
