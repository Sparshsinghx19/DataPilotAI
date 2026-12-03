"""Operations state (Milestone 7, docs/operations.md): schedules, occurrences, alerts, rules.

PostgreSQL is authoritative for all of it; Redis only carries execution ids.

* ``pipeline_schedules`` — a recurring (or one-time) run of one *approved* configuration: it binds
  one pipeline version, approval, target and input dataset and never follows a newer version.
  ``revision`` increases with every configuration change (history in
  ``pipeline_schedule_revisions``). ``principal_user_id`` is the person on whose authority runs are
  submitted (the creator, or whoever last re-authorized it); their membership is re-checked for
  every occurrence.
* ``pipeline_schedule_occurrences`` — one logical due time of a schedule. ``(schedule_id,
  scheduled_for)`` is unique, and an execution references at most one occurrence
  (``pipeline_executions.occurrence_id`` is unique), so concurrent schedulers cannot create two
  runs for the same occurrence.
* ``monitoring_rules`` — workspace monitoring thresholds. Independent of a plan's failure policy:
  a rule raises alerts, it never changes how a pipeline runs.
* ``operational_alerts`` — durable, deduplicated alerts (one unresolved alert per fingerprint).
* ``service_heartbeats`` — liveness of the scheduler and workers (deployment-level, not tenant
  data; tenants only see derived availability).
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.pipeline import JSONType

SCHEDULE_KINDS = ("once", "interval", "daily", "weekly", "cron")
SCHEDULE_STATES = ("active", "paused", "blocked", "completed", "disabled", "archived")
MISFIRE_POLICIES = ("skip", "run_latest")
OVERLAP_POLICIES = ("skip",)
OCCURRENCE_STATUSES = ("pending", "submitted", "skipped", "blocked", "missed", "failed")
OCCURRENCE_TRIGGERS = ("scheduled", "manual")
ALERT_STATUSES = ("open", "acknowledged", "resolved")
ALERT_SEVERITIES = ("info", "warning", "critical")
RULE_KINDS = ("rejection_rate", "empty_output", "empty_input", "volume_change", "null_percentage")


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _created() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class PipelineSchedule(Base):
    __tablename__ = "pipeline_schedules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            ondelete="CASCADE",
            name="fk_pipeline_schedules_workspace_pipeline",
        ),
        CheckConstraint(_in("kind", SCHEDULE_KINDS), name="kind_valid"),
        CheckConstraint(_in("state", SCHEDULE_STATES), name="state_valid"),
        CheckConstraint(_in("misfire_policy", MISFIRE_POLICIES), name="misfire_valid"),
        CheckConstraint(_in("overlap_policy", OVERLAP_POLICIES), name="overlap_valid"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        Index("ix_pipeline_schedules_due", "state", "next_run_at"),
        Index("ix_pipeline_schedules_workspace", "workspace_id", "created_at"),
        Index("ix_pipeline_schedules_pipeline", "pipeline_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    target: Mapped[str] = mapped_column(String(16), nullable=False)
    approval_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_approvals.id", ondelete="SET NULL"), nullable=True
    )
    dataset_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    dataset_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    cron_expression: Mapped[str | None] = mapped_column(String(120), nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Anchor for interval schedules and the instant of a one-time schedule (UTC).
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    misfire_policy: Mapped[str] = mapped_column(String(16), nullable=False)
    overlap_policy: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    state_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    principal_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PipelineScheduleRevision(Base):
    """Immutable record of a schedule configuration (one row per revision)."""

    __tablename__ = "pipeline_schedule_revisions"
    __table_args__ = (
        UniqueConstraint("schedule_id", "revision", name="uq_pipeline_schedule_revisions"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    schedule_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_schedules.id", ondelete="CASCADE"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    change: Mapped[str] = mapped_column(String(32), nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    changed_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created()


class PipelineScheduleOccurrence(Base):
    __tablename__ = "pipeline_schedule_occurrences"
    __table_args__ = (
        UniqueConstraint("schedule_id", "scheduled_for", name="uq_schedule_occurrences_due"),
        CheckConstraint(_in("status", OCCURRENCE_STATUSES), name="status_valid"),
        CheckConstraint(_in("trigger", OCCURRENCE_TRIGGERS), name="trigger_valid"),
        Index("ix_schedule_occurrences_schedule", "schedule_id", "scheduled_for"),
        Index("ix_schedule_occurrences_pending", "status", "claimed_at"),
        Index("ix_schedule_occurrences_workspace", "workspace_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    schedule_id: Mapped[UUID] = mapped_column(
        ForeignKey("pipeline_schedules.id", ondelete="CASCADE"), nullable=False
    )
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, default="scheduled")
    schedule_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    approval_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_approvals.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _created()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MonitoringRule(Base):
    __tablename__ = "monitoring_rules"
    __table_args__ = (
        CheckConstraint(_in("kind", RULE_KINDS), name="kind_valid"),
        CheckConstraint(_in("severity", ALERT_SEVERITIES), name="severity_valid"),
        Index("ix_monitoring_rules_workspace", "workspace_id", "enabled"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    # NULL: every pipeline of the workspace.
    pipeline_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # Basis points for rates and percentages (500 = 5.00%); unused for empty_* rules.
    threshold_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    min_baseline_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class OperationalAlert(Base):
    __tablename__ = "operational_alerts"
    __table_args__ = (
        CheckConstraint(_in("status", ALERT_STATUSES), name="status_valid"),
        CheckConstraint(_in("severity", ALERT_SEVERITIES), name="severity_valid"),
        # One unresolved alert per fingerprint: repeats increment it instead of piling up.
        Index(
            "uq_operational_alerts_open_fingerprint",
            "workspace_id",
            "fingerprint",
            unique=True,
            postgresql_where=text("status <> 'resolved'"),
            sqlite_where=text("status <> 'resolved'"),
        ),
        Index("ix_operational_alerts_workspace", "workspace_id", "status", "last_seen_at"),
        Index("ix_operational_alerts_resolved", "status", "resolved_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    remediation: Mapped[str] = mapped_column(Text, nullable=False)
    pipeline_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipelines.id", ondelete="SET NULL"), nullable=True
    )
    schedule_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_schedules.id", ondelete="SET NULL"), nullable=True
    )
    execution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pipeline_executions.id", ondelete="SET NULL"), nullable=True
    )
    dataset_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    rule_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("monitoring_rules.id", ondelete="SET NULL"), nullable=True
    )
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen_at: Mapped[datetime] = _created()
    last_seen_at: Mapped[datetime] = _created()
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolution_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class ServiceHeartbeat(Base):
    """Liveness of a background process instance (``kind``: scheduler or worker)."""

    __tablename__ = "service_heartbeats"
    __table_args__ = (Index("ix_service_heartbeats_kind", "kind", "last_seen_at"),)

    instance_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = _created()
    last_seen_at: Mapped[datetime] = _created()
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
