"""Execution approvals, review resolutions and pipeline executions (Milestone 6, docs/execution.md).

PostgreSQL is the authoritative execution state: queue messages only carry an execution id.

* ``pipeline_review_resolutions`` — a reviewer's recorded answer to one human-resolvable M5
  review finding (allowlisted codes only). Resolutions feed the validator; they never turn a
  blocking finding or a mandatory policy violation into a pass.
* ``pipeline_approvals`` — an immutable human approval of one exact execution configuration:
  version, spec hash, artifact + package hash, target, compiler/validator versions, validation
  report + digest, policy context, input dataset + checksum, limits and failure policy. Revocation
  sets ``revoked_*``; nothing else is ever updated.
* ``pipeline_executions`` — one run: state machine (app/execution/states.py), attempts,
  heartbeat, measured metrics and server-generated object-storage keys for its outputs.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.pipeline import JSONType

EXECUTION_STATUSES = (
    "queued",
    "preparing",
    "running",
    "cancelling",
    "succeeded",
    "succeeded_with_warnings",
    "failed",
    "cancelled",
    "timed_out",
)

# How a run was started (M7): a person, a schedule occurrence, or a person retrying a failed run.
# Infrastructure retries re-queue the same execution (``attempts``); they are not new runs.
EXECUTION_TRIGGERS = ("manual", "scheduled", "retry")


def _now() -> datetime:
    return datetime.now(UTC)


def _pipeline_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["workspace_id", "pipeline_id"],
        ["pipelines.workspace_id", "pipelines.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_workspace_pipeline",
    )


class PipelineReviewResolution(Base):
    __tablename__ = "pipeline_review_resolutions"
    __table_args__ = (
        _pipeline_fk("pipeline_review_resolutions"),
        UniqueConstraint(
            "pipeline_version_id", "fingerprint", name="uq_pipeline_review_resolutions_finding"
        ),
        CheckConstraint("decision IN ('confirmed')", name="decision_valid"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    validation_report_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_validation_reports.id", ondelete="SET NULL"), nullable=True
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(String(255), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    reviewer_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class PipelineApproval(Base):
    __tablename__ = "pipeline_approvals"
    __table_args__ = (
        _pipeline_fk("pipeline_approvals"),
        CheckConstraint("target IN ('pandas', 'sql', 'pyspark', 'yaml')", name="target_valid"),
        Index("ix_pipeline_approvals_version", "pipeline_version_id", "created_at"),
        Index("ix_pipeline_approvals_workspace", "workspace_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    target: Mapped[str] = mapped_column(String(16), nullable=False)
    spec_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_artifacts.id", ondelete="SET NULL"), nullable=True
    )
    package_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    compiler_version: Mapped[str] = mapped_column(String(32), nullable=False)
    validator_version: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_report_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_validation_reports.id", ondelete="SET NULL"), nullable=True
    )
    report_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    dataset_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    binding: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    limits: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    failure_policy: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    approved_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class PipelineExecution(Base):
    __tablename__ = "pipeline_executions"
    __table_args__ = (
        _pipeline_fk("pipeline_executions"),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in EXECUTION_STATUSES) + ")",
            name="status_valid",
        ),
        UniqueConstraint(
            "workspace_id", "idempotency_key", name="uq_pipeline_executions_idempotency"
        ),
        Index("ix_pipeline_executions_workspace", "workspace_id", "created_at"),
        Index("ix_pipeline_executions_pipeline", "pipeline_id", "created_at"),
        Index("ix_pipeline_executions_status", "status", "heartbeat_at"),
        CheckConstraint(
            "trigger IN (" + ", ".join(f"'{t}'" for t in EXECUTION_TRIGGERS) + ")",
            name="trigger_valid",
        ),
        UniqueConstraint("occurrence_id", name="uq_pipeline_executions_occurrence"),
        Index("ix_pipeline_executions_workspace_status", "workspace_id", "status", "created_at"),
        Index("ix_pipeline_executions_workspace_finished", "workspace_id", "finished_at"),
        Index("ix_pipeline_executions_dataset", "dataset_id", "created_at"),
        Index("ix_pipeline_executions_schedule", "schedule_id", "created_at"),
        Index("ix_pipeline_executions_retry_of", "retry_of_execution_id"),
        Index("ix_pipeline_executions_alerts_pending", "alerts_evaluated_at", "finished_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    approval_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_approvals.id", ondelete="CASCADE"), nullable=False
    )
    artifact_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_artifacts.id", ondelete="SET NULL"), nullable=True
    )
    dataset_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    target: Mapped[str] = mapped_column(String(16), nullable=False)
    backend: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dispatch_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    requested_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancelled_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    runner_image: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    events: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    output_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rejected_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    rejected_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rejected_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    outputs_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # --- Milestone 7: trigger provenance, retry backoff and queryable measurements -----------
    trigger: Mapped[str] = mapped_column(
        String(16), nullable=False, default="manual", server_default="manual"
    )
    schedule_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_schedules.id", ondelete="SET NULL"), nullable=True
    )
    occurrence_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "pipeline_schedule_occurrences.id",
            ondelete="SET NULL",
            name="fk_pipeline_executions_occurrence",
        ),
        nullable=True,
    )
    retry_of_execution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "pipeline_executions.id", ondelete="SET NULL", name="fk_pipeline_executions_retry_of"
        ),
        nullable=True,
    )
    # Earliest time a re-queued (transient failure) run may be claimed again (backoff).
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Copies of measured metrics (set when the run finishes) so operations queries aggregate in
    # SQL without reading JSON. NULL means not measured, never zero.
    input_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rejected_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Set once the operations monitor has evaluated this finished run (alerts and rules).
    alerts_evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
