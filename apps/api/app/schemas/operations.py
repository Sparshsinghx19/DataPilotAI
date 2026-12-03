"""Operations API contract (Milestone 7, docs/api-specification.md §Operations)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

ScheduleKind = Literal["once", "interval", "daily", "weekly", "cron"]
ScheduleState = Literal["active", "paused", "blocked", "completed", "disabled", "archived"]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Severity = Literal["info", "warning", "critical"]
RuleKind = Literal[
    "rejection_rate", "empty_output", "empty_input", "volume_change", "null_percentage"
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimingFields(_Strict):
    kind: ScheduleKind
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    cron_expression: str | None = Field(default=None, max_length=120)
    interval_seconds: int | None = Field(default=None, ge=60, le=366 * 86_400)
    time_of_day: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekdays: list[Weekday] = Field(default_factory=list, max_length=7)
    start_at: datetime | None = None
    end_at: datetime | None = None


class SchedulePreviewRequest(TimingFields):
    approval_id: UUID | None = None
    count: int = Field(default=8, ge=1, le=20)


class ScheduleCreateRequest(TimingFields):
    approval_id: UUID
    name: str = Field(default="", max_length=120)
    misfire_policy: Literal["skip", "run_latest"] = "skip"
    overlap_policy: Literal["skip"] = "skip"


class ScheduleUpdateRequest(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    misfire_policy: Literal["skip", "run_latest"] | None = None
    timing: TimingFields | None = None


class AttachApprovalRequest(_Strict):
    approval_id: UUID


class ScheduleActionRequest(_Strict):
    action: Literal["pause", "resume", "disable", "archive"]


class Occurrence(BaseModel):
    at: datetime
    beyond_approval: bool


class SchedulePreviewResponse(BaseModel):
    description: str
    cron_expression: str | None
    timezone: str
    approval_expires_at: datetime | None
    occurrences: list[Occurrence]
    covered_by_approval: int


class LastExecution(BaseModel):
    id: UUID
    status: str
    created_at: datetime


class ScheduleResponse(BaseModel):
    id: UUID
    name: str
    pipeline_id: UUID
    pipeline_name: str | None
    version: int
    target: str
    approval_id: UUID | None
    approval_expires_at: datetime | None
    approval_revoked: bool
    dataset_id: UUID | None
    dataset_checksum: str
    dataset_name: str | None
    kind: ScheduleKind
    description: str
    cron_expression: str | None
    interval_seconds: int | None
    time_of_day: str | None
    weekdays: list[str]
    start_at: datetime | None
    end_at: datetime | None
    timezone: str
    misfire_policy: str
    overlap_policy: str
    state: ScheduleState
    state_code: str | None
    state_reason: str | None
    next_run_at: datetime | None
    last_run_at: datetime | None
    upcoming: list[Occurrence]
    revision: int
    principal_user_id: UUID | None
    created_by_user_id: UUID | None
    created_at: datetime
    updated_at: datetime
    last_execution: LastExecution | None


class ScheduleListResponse(BaseModel):
    items: list[ScheduleResponse]
    total: int
    offset: int
    limit: int


class OccurrenceResponse(BaseModel):
    id: UUID
    schedule_id: UUID
    scheduled_for: datetime
    trigger: Literal["scheduled", "manual"]
    status: Literal["pending", "submitted", "skipped", "blocked", "missed", "failed"]
    reason_code: str | None
    reason: str | None
    schedule_revision: int
    approval_id: UUID | None
    attempts: int
    created_at: datetime
    resolved_at: datetime | None
    execution_id: UUID | None
    execution_status: str | None


class OccurrenceListResponse(BaseModel):
    items: list[OccurrenceResponse]
    total: int
    offset: int
    limit: int


# ------------------------------------------------------------------------------------ alerts


class AlertResponse(BaseModel):
    id: UUID
    fingerprint: str
    category: str
    severity: Severity
    status: Literal["open", "acknowledged", "resolved"]
    title: str
    message: str
    remediation: str
    pipeline_id: UUID | None
    schedule_id: UUID | None
    execution_id: UUID | None
    dataset_id: UUID | None
    rule_id: UUID | None
    details: dict[str, Any]
    occurrence_count: int
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by_user_id: UUID | None
    resolved_at: datetime | None
    resolved_by_user_id: UUID | None
    resolution_reason: str | None


class AlertListResponse(BaseModel):
    items: list[AlertResponse]
    total: int
    offset: int
    limit: int


class AlertCountsResponse(BaseModel):
    open: int
    acknowledged: int
    by_severity: dict[str, int]


class ResolveAlertRequest(_Strict):
    reason: str = Field(min_length=3, max_length=500)


class RuleRequest(_Strict):
    kind: RuleKind
    pipeline_id: UUID | None = None
    threshold_percent: float | None = Field(default=None, ge=0, le=100_000)
    column: str | None = Field(default=None, min_length=1, max_length=255)
    min_baseline_runs: int = Field(default=3, ge=1, le=10)
    severity: Severity = "warning"
    enabled: bool = True

    @model_validator(mode="after")
    def _threshold(self) -> RuleRequest:
        needs = self.kind in {"rejection_rate", "volume_change", "null_percentage"}
        if needs and self.threshold_percent is None:
            raise ValueError("threshold_percent is required for this rule kind")
        if (
            self.kind in {"rejection_rate", "null_percentage"}
            and (self.threshold_percent or 0) > 100
        ):
            raise ValueError("threshold_percent must be at most 100 for this rule kind")
        return self


class RuleUpdateRequest(_Strict):
    threshold_percent: float | None = Field(default=None, ge=0, le=100_000)
    severity: Severity | None = None
    enabled: bool | None = None
    min_baseline_runs: int | None = Field(default=None, ge=1, le=10)


class RuleResponse(BaseModel):
    id: UUID
    kind: RuleKind
    pipeline_id: UUID | None
    pipeline_name: str | None
    threshold_percent: float | None
    column: str | None
    min_baseline_runs: int
    severity: Severity
    enabled: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------- monitoring


class TimeRange(BaseModel):
    start: datetime
    end: datetime


class AlertCounts(BaseModel):
    open: int
    acknowledged: int
    by_severity: dict[str, int]


class OverviewResponse(BaseModel):
    range: TimeRange
    total: int
    by_status: dict[str, int]
    succeeded: int
    succeeded_with_warnings: int
    failed: int
    cancelled: int
    timed_out: int
    queued: int
    running: int
    success_rate: float | None
    success_rate_denominator: int
    input_rows: int | None
    input_rows_measured_runs: int
    output_rows: int | None
    rejected_rows: int | None
    rejection_rate: float | None
    duration_samples: int
    duration_median_ms: float | None
    duration_p95_ms: float | None
    schedules: dict[str, int]
    alerts: AlertCounts


class ActivityPoint(BaseModel):
    start: datetime
    succeeded: int
    warnings: int
    failed: int
    cancelled: int
    active: int


class ActivityResponse(BaseModel):
    bucket_seconds: int
    points: list[ActivityPoint]
    truncated: bool


class PipelineHealth(BaseModel):
    pipeline_id: UUID
    name: str
    runs: int
    succeeded: int
    failed: int
    success_rate: float | None
    last_status: str | None
    last_run_at: datetime | None


class HistoryItem(BaseModel):
    id: UUID
    pipeline_id: UUID
    pipeline_name: str | None
    version: int
    dataset_id: UUID | None
    dataset_name: str | None
    dataset_deleted: bool
    trigger: Literal["manual", "scheduled", "retry"]
    schedule_id: UUID | None
    schedule_name: str | None
    occurrence_id: UUID | None
    scheduled_for: datetime | None
    retry_of_execution_id: UUID | None
    status: str
    failure_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    queue_ms: int | None
    duration_ms: int | None
    input_rows: int | None
    output_rows: int | None
    rejected_rows: int | None
    failure_policy: str | None
    attempts: int
    requested_by_user_id: UUID | None


class HistoryResponse(BaseModel):
    items: list[HistoryItem]
    total: int
    offset: int
    limit: int


class Summary(BaseModel):
    samples: int
    median: float | None
    p95: float | None


class PerformanceResponse(BaseModel):
    range: TimeRange
    runs_sampled: int
    stages: dict[str, Summary]
    throughput_rows_per_second: Summary
    input_bytes: Summary
    output_bytes: Summary
    runs_with_infrastructure_retries: int
    user_retries: int
    exit_reasons: dict[str, int]
    configured_limits: dict[str, Any]
    measured_usage: dict[str, Any]


class HealthResponse(BaseModel):
    checked_at: datetime
    database: dict[str, Any]
    queue: dict[str, Any]
    worker: dict[str, Any]
    scheduler: dict[str, Any]
    runner: dict[str, Any]
    workspace: dict[str, int]


class AttemptItem(BaseModel):
    id: UUID
    trigger: str
    status: str
    failure_code: str | None
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    retry_of_execution_id: UUID | None


class RetryEligibilityResponse(BaseModel):
    execution_id: UUID
    eligible: bool
    category: Literal["transient", "deterministic", "not_applicable"]
    failure_code: str | None
    explanation: str
    reasons: list[str]
    approval_reasons: list[str]
    infrastructure_attempts: int
    max_infrastructure_attempts: int
    attempts: list[AttemptItem]
