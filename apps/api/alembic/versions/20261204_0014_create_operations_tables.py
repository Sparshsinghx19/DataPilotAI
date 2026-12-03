"""create operations tables (Milestone 7 scheduling, monitoring, alerts)

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-04 09:00:00.000000+00:00

Additive: schedules, schedule revisions, schedule occurrences, monitoring rules, operational
alerts and service heartbeats, plus nullable trigger/retry/measurement columns on
``pipeline_executions``. Existing executions get ``trigger='manual'`` (every M6 run was started by
a person), their measurements copied from the recorded metrics JSON, and are marked as already
evaluated by the monitor so the upgrade does not raise a burst of alerts for old history.

Downgrade removes the new tables and columns, and therefore every schedule, occurrence, rule and
alert recorded after the upgrade (M6 execution history itself is kept).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _ts(name: str, *, nullable: bool = True, now: bool = False) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.text("now()") if now else None,
    )


def _fk(
    table: str, column: str, target: str, ondelete: str, name: str | None = None
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=name or op.f(f"fk_{table}_{column}_{target}"),
        ondelete=ondelete,
    )


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    t = "pipeline_schedules"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_checksum", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("cron_expression", sa.String(length=120), nullable=True),
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
        _ts("start_at"),
        _ts("end_at"),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("misfire_policy", sa.String(length=16), nullable=False),
        sa.Column("overlap_policy", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("state_code", sa.String(length=64), nullable=True),
        sa.Column("state_reason", sa.Text(), nullable=True),
        _ts("next_run_at"),
        _ts("last_run_at"),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("principal_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        _ts("created_at", nullable=False, now=True),
        _ts("updated_at", nullable=False, now=True),
        _ts("archived_at"),
        sa.CheckConstraint(
            _in("kind", ("once", "interval", "daily", "weekly", "cron")),
            name=op.f(f"ck_{t}_kind_valid"),
        ),
        sa.CheckConstraint(
            _in("state", ("active", "paused", "blocked", "completed", "disabled", "archived")),
            name=op.f(f"ck_{t}_state_valid"),
        ),
        sa.CheckConstraint(
            _in("misfire_policy", ("skip", "run_latest")), name=op.f(f"ck_{t}_misfire_valid")
        ),
        sa.CheckConstraint(_in("overlap_policy", ("skip",)), name=op.f(f"ck_{t}_overlap_valid")),
        sa.CheckConstraint("revision >= 1", name=op.f(f"ck_{t}_revision_positive")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            name="fk_pipeline_schedules_workspace_pipeline",
            ondelete="CASCADE",
        ),
        _fk(t, "pipeline_version_id", "pipeline_versions", "CASCADE"),
        _fk(t, "approval_id", "pipeline_approvals", "SET NULL"),
        _fk(t, "dataset_id", "datasets", "SET NULL"),
        _fk(t, "principal_user_id", "users", "SET NULL"),
        _fk(t, "created_by_user_id", "users", "SET NULL"),
        _fk(t, "updated_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    op.create_index("ix_pipeline_schedules_due", t, ["state", "next_run_at"])
    op.create_index("ix_pipeline_schedules_workspace", t, ["workspace_id", "created_at"])
    op.create_index("ix_pipeline_schedules_pipeline", t, ["pipeline_id"])

    t = "pipeline_schedule_revisions"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("change", sa.String(length=32), nullable=False),
        sa.Column("config", _json(), nullable=False),
        sa.Column("changed_by_user_id", sa.Uuid(), nullable=True),
        _ts("created_at", nullable=False, now=True),
        _fk(t, "workspace_id", "workspaces", "CASCADE"),
        _fk(t, "schedule_id", "pipeline_schedules", "CASCADE"),
        _fk(t, "changed_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("schedule_id", "revision", name="uq_pipeline_schedule_revisions"),
    )

    t = "pipeline_schedule_occurrences"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        _ts("scheduled_for", nullable=False),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("schedule_revision", sa.Integer(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        _ts("claimed_at"),
        sa.Column("claimed_by", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        _ts("created_at", nullable=False, now=True),
        _ts("resolved_at"),
        sa.CheckConstraint(
            _in("status", ("pending", "submitted", "skipped", "blocked", "missed", "failed")),
            name=op.f(f"ck_{t}_status_valid"),
        ),
        sa.CheckConstraint(
            _in("trigger", ("scheduled", "manual")), name=op.f(f"ck_{t}_trigger_valid")
        ),
        _fk(t, "workspace_id", "workspaces", "CASCADE"),
        _fk(t, "schedule_id", "pipeline_schedules", "CASCADE"),
        _fk(t, "approval_id", "pipeline_approvals", "SET NULL"),
        _fk(t, "requested_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("schedule_id", "scheduled_for", name="uq_schedule_occurrences_due"),
    )
    op.create_index("ix_schedule_occurrences_schedule", t, ["schedule_id", "scheduled_for"])
    op.create_index("ix_schedule_occurrences_pending", t, ["status", "claimed_at"])
    op.create_index("ix_schedule_occurrences_workspace", t, ["workspace_id", "created_at"])

    t = "monitoring_rules"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("threshold_bps", sa.Integer(), nullable=True),
        sa.Column("column", sa.String(length=255), nullable=True),
        sa.Column("min_baseline_runs", sa.Integer(), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        _ts("created_at", nullable=False, now=True),
        _ts("updated_at", nullable=False, now=True),
        sa.CheckConstraint(
            _in(
                "kind",
                (
                    "rejection_rate",
                    "empty_output",
                    "empty_input",
                    "volume_change",
                    "null_percentage",
                ),
            ),
            name=op.f(f"ck_{t}_kind_valid"),
        ),
        sa.CheckConstraint(
            _in("severity", ("info", "warning", "critical")), name=op.f(f"ck_{t}_severity_valid")
        ),
        _fk(t, "workspace_id", "workspaces", "CASCADE"),
        _fk(t, "pipeline_id", "pipelines", "CASCADE"),
        _fk(t, "created_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    op.create_index("ix_monitoring_rules_workspace", t, ["workspace_id", "enabled"])

    t = "operational_alerts"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=48), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("remediation", sa.Text(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=True),
        sa.Column("schedule_id", sa.Uuid(), nullable=True),
        sa.Column("execution_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("rule_id", sa.Uuid(), nullable=True),
        sa.Column("details", _json(), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        _ts("first_seen_at", nullable=False, now=True),
        _ts("last_seen_at", nullable=False, now=True),
        _ts("acknowledged_at"),
        sa.Column("acknowledged_by_user_id", sa.Uuid(), nullable=True),
        _ts("resolved_at"),
        sa.Column("resolved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("resolution_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            _in("status", ("open", "acknowledged", "resolved")), name=op.f(f"ck_{t}_status_valid")
        ),
        sa.CheckConstraint(
            _in("severity", ("info", "warning", "critical")), name=op.f(f"ck_{t}_severity_valid")
        ),
        _fk(t, "workspace_id", "workspaces", "CASCADE"),
        _fk(t, "pipeline_id", "pipelines", "SET NULL"),
        _fk(t, "schedule_id", "pipeline_schedules", "SET NULL"),
        _fk(t, "execution_id", "pipeline_executions", "SET NULL"),
        _fk(t, "dataset_id", "datasets", "SET NULL"),
        _fk(t, "rule_id", "monitoring_rules", "SET NULL"),
        _fk(t, "acknowledged_by_user_id", "users", "SET NULL"),
        _fk(t, "resolved_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    op.create_index(
        "uq_operational_alerts_open_fingerprint",
        t,
        ["workspace_id", "fingerprint"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved'"),
    )
    op.create_index(
        "ix_operational_alerts_workspace", t, ["workspace_id", "status", "last_seen_at"]
    )
    op.create_index("ix_operational_alerts_resolved", t, ["status", "resolved_at"])

    t = "service_heartbeats"
    op.create_table(
        t,
        sa.Column("instance_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        _ts("started_at", nullable=False, now=True),
        _ts("last_seen_at", nullable=False, now=True),
        sa.Column("details", _json(), nullable=False),
        sa.PrimaryKeyConstraint("instance_id", name=op.f(f"pk_{t}")),
    )
    op.create_index("ix_service_heartbeats_kind", t, ["kind", "last_seen_at"])

    t = "pipeline_executions"
    op.add_column(
        t, sa.Column("trigger", sa.String(length=16), nullable=False, server_default="manual")
    )
    for name in ("schedule_id", "occurrence_id", "retry_of_execution_id"):
        op.add_column(t, sa.Column(name, sa.Uuid(), nullable=True))
    op.add_column(t, _ts("next_attempt_at"))
    for name in ("input_rows", "output_rows", "rejected_rows", "duration_ms"):
        op.add_column(t, sa.Column(name, sa.BigInteger(), nullable=True))
    op.add_column(t, _ts("alerts_evaluated_at"))
    op.create_check_constraint(
        op.f(f"ck_{t}_trigger_valid"), t, _in("trigger", ("manual", "scheduled", "retry"))
    )
    op.create_foreign_key(
        op.f(f"fk_{t}_schedule_id_pipeline_schedules"),
        t,
        "pipeline_schedules",
        ["schedule_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_pipeline_executions_occurrence",
        t,
        "pipeline_schedule_occurrences",
        ["occurrence_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_pipeline_executions_retry_of",
        t,
        "pipeline_executions",
        ["retry_of_execution_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint("uq_pipeline_executions_occurrence", t, ["occurrence_id"])
    op.create_index(
        "ix_pipeline_executions_workspace_status", t, ["workspace_id", "status", "created_at"]
    )
    op.create_index("ix_pipeline_executions_workspace_finished", t, ["workspace_id", "finished_at"])
    op.create_index("ix_pipeline_executions_dataset", t, ["dataset_id", "created_at"])
    op.create_index("ix_pipeline_executions_schedule", t, ["schedule_id", "created_at"])
    op.create_index("ix_pipeline_executions_retry_of", t, ["retry_of_execution_id"])
    op.create_index(
        "ix_pipeline_executions_alerts_pending", t, ["alerts_evaluated_at", "finished_at"]
    )
    # Backfill queryable measurements from the recorded metrics (values the worker measured;
    # absent keys stay NULL = not measured). Historical runs are not re-evaluated for alerts.
    op.execute(
        """
        UPDATE pipeline_executions SET
            input_rows = CASE WHEN metrics->>'input_rows' IS NOT NULL
                THEN (metrics->>'input_rows')::bigint END,
            output_rows = CASE WHEN metrics->>'output_rows' IS NOT NULL
                THEN (metrics->>'output_rows')::bigint END,
            rejected_rows = CASE WHEN metrics->>'rejected_rows' IS NOT NULL
                THEN (metrics->>'rejected_rows')::bigint END,
            duration_ms = CASE WHEN started_at IS NOT NULL AND finished_at IS NOT NULL
                THEN (EXTRACT(EPOCH FROM (finished_at - started_at)) * 1000)::bigint END,
            alerts_evaluated_at = now()
        """
    )


def downgrade() -> None:
    t = "pipeline_executions"
    for index in (
        "ix_pipeline_executions_alerts_pending",
        "ix_pipeline_executions_retry_of",
        "ix_pipeline_executions_schedule",
        "ix_pipeline_executions_dataset",
        "ix_pipeline_executions_workspace_finished",
        "ix_pipeline_executions_workspace_status",
    ):
        op.drop_index(index, table_name=t)
    op.drop_constraint("uq_pipeline_executions_occurrence", t, type_="unique")
    op.drop_constraint("fk_pipeline_executions_retry_of", t, type_="foreignkey")
    op.drop_constraint("fk_pipeline_executions_occurrence", t, type_="foreignkey")
    op.drop_constraint(op.f(f"fk_{t}_schedule_id_pipeline_schedules"), t, type_="foreignkey")
    op.drop_constraint(op.f(f"ck_{t}_trigger_valid"), t, type_="check")
    for name in (
        "alerts_evaluated_at",
        "duration_ms",
        "rejected_rows",
        "output_rows",
        "input_rows",
        "next_attempt_at",
        "retry_of_execution_id",
        "occurrence_id",
        "schedule_id",
        "trigger",
    ):
        op.drop_column(t, name)
    op.drop_index("ix_service_heartbeats_kind", table_name="service_heartbeats")
    op.drop_table("service_heartbeats")
    for index in (
        "ix_operational_alerts_resolved",
        "ix_operational_alerts_workspace",
        "uq_operational_alerts_open_fingerprint",
    ):
        op.drop_index(index, table_name="operational_alerts")
    op.drop_table("operational_alerts")
    op.drop_index("ix_monitoring_rules_workspace", table_name="monitoring_rules")
    op.drop_table("monitoring_rules")
    for index in (
        "ix_schedule_occurrences_workspace",
        "ix_schedule_occurrences_pending",
        "ix_schedule_occurrences_schedule",
    ):
        op.drop_index(index, table_name="pipeline_schedule_occurrences")
    op.drop_table("pipeline_schedule_occurrences")
    op.drop_table("pipeline_schedule_revisions")
    for index in (
        "ix_pipeline_schedules_pipeline",
        "ix_pipeline_schedules_workspace",
        "ix_pipeline_schedules_due",
    ):
        op.drop_index(index, table_name="pipeline_schedules")
    op.drop_table("pipeline_schedules")
