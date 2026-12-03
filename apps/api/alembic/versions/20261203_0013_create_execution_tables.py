"""create execution tables (Milestone 6 secure pipeline execution)

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-03 18:00:00.000000+00:00

Additive only: review resolutions, execution approvals and executions (workspace-scoped through
the composite foreign key to pipelines), plus a nullable ``datasets.source_execution_id``
provenance link for outputs saved as datasets. Existing rows are not touched.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = (
    "'queued', 'preparing', 'running', 'cancelling', 'succeeded', 'succeeded_with_warnings', "
    "'failed', 'cancelled', 'timed_out'"
)


def _json() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _ts(name: str, *, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _pipeline_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["workspace_id", "pipeline_id"],
        ["pipelines.workspace_id", "pipelines.id"],
        name=f"fk_{table}_workspace_pipeline",
        ondelete="CASCADE",
    )


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=op.f(f"fk_{table}_{column}_{target}"),
        ondelete=ondelete,
    )


def upgrade() -> None:
    t = "pipeline_review_resolutions"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("validation_report_id", sa.Uuid(), nullable=True),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("path", sa.String(length=255), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("evidence", _json(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("reviewer_user_id", sa.Uuid(), nullable=True),
        _created(),
        sa.CheckConstraint("decision IN ('confirmed')", name=op.f(f"ck_{t}_decision_valid")),
        _pipeline_fk(t),
        _fk(t, "pipeline_version_id", "pipeline_versions", "CASCADE"),
        _fk(t, "validation_report_id", "pipeline_validation_reports", "SET NULL"),
        _fk(t, "reviewer_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint(
            "pipeline_version_id", "fingerprint", name="uq_pipeline_review_resolutions_finding"
        ),
    )

    t = "pipeline_approvals"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=True),
        sa.Column("package_sha256", sa.String(length=64), nullable=False),
        sa.Column("compiler_version", sa.String(length=32), nullable=False),
        sa.Column("validator_version", sa.String(length=32), nullable=False),
        sa.Column("validation_report_id", sa.Uuid(), nullable=True),
        sa.Column("report_sha256", sa.String(length=64), nullable=False),
        sa.Column("policy_context_hash", sa.String(length=64), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_checksum", sa.String(length=64), nullable=False),
        sa.Column("binding", _json(), nullable=False),
        sa.Column("limits", _json(), nullable=False),
        sa.Column("failure_policy", _json(), nullable=False),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        _created(),
        _ts("expires_at", nullable=False),
        _ts("revoked_at"),
        sa.Column("revoked_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("revocation_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "target IN ('pandas', 'sql', 'pyspark', 'yaml')", name=op.f(f"ck_{t}_target_valid")
        ),
        _pipeline_fk(t),
        _fk(t, "pipeline_version_id", "pipeline_versions", "CASCADE"),
        _fk(t, "artifact_id", "pipeline_artifacts", "SET NULL"),
        _fk(t, "validation_report_id", "pipeline_validation_reports", "SET NULL"),
        _fk(t, "dataset_id", "datasets", "SET NULL"),
        _fk(t, "approved_by_user_id", "users", "SET NULL"),
        _fk(t, "revoked_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    op.create_index("ix_pipeline_approvals_version", t, ["pipeline_version_id", "created_at"])
    op.create_index("ix_pipeline_approvals_workspace", t, ["workspace_id", "created_at"])

    t = "pipeline_executions"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("backend", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("dispatch_count", sa.Integer(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("cancelled_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("runner_image", sa.String(length=160), nullable=True),
        _created(),
        _ts("enqueued_at"),
        _ts("started_at"),
        _ts("heartbeat_at"),
        _ts("finished_at"),
        sa.Column("failure_code", sa.String(length=64), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("metrics", _json(), nullable=False),
        sa.Column("warnings", _json(), nullable=False),
        sa.Column("events", _json(), nullable=False),
        sa.Column("output_key", sa.String(length=512), nullable=True),
        sa.Column("output_sha256", sa.String(length=64), nullable=True),
        sa.Column("output_bytes", sa.BigInteger(), nullable=True),
        sa.Column("rejected_key", sa.String(length=512), nullable=True),
        sa.Column("rejected_sha256", sa.String(length=64), nullable=True),
        sa.Column("rejected_bytes", sa.BigInteger(), nullable=True),
        _ts("outputs_purged_at"),
        sa.CheckConstraint(f"status IN ({_STATUSES})", name=op.f(f"ck_{t}_status_valid")),
        _pipeline_fk(t),
        _fk(t, "pipeline_version_id", "pipeline_versions", "CASCADE"),
        _fk(t, "approval_id", "pipeline_approvals", "CASCADE"),
        _fk(t, "artifact_id", "pipeline_artifacts", "SET NULL"),
        _fk(t, "dataset_id", "datasets", "SET NULL"),
        _fk(t, "requested_by_user_id", "users", "SET NULL"),
        _fk(t, "cancelled_by_user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint(
            "workspace_id", "idempotency_key", name="uq_pipeline_executions_idempotency"
        ),
    )
    op.create_index("ix_pipeline_executions_workspace", t, ["workspace_id", "created_at"])
    op.create_index("ix_pipeline_executions_pipeline", t, ["pipeline_id", "created_at"])
    op.create_index("ix_pipeline_executions_status", t, ["status", "heartbeat_at"])

    op.add_column("datasets", sa.Column("source_execution_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_datasets_source_execution_id_pipeline_executions"),
        "datasets",
        "pipeline_executions",
        ["source_execution_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        op.f("uq_datasets_source_execution_id"), "datasets", ["source_execution_id"]
    )


def downgrade() -> None:
    op.drop_constraint(op.f("uq_datasets_source_execution_id"), "datasets", type_="unique")
    op.drop_constraint(
        op.f("fk_datasets_source_execution_id_pipeline_executions"), "datasets", type_="foreignkey"
    )
    op.drop_column("datasets", "source_execution_id")
    for index, table in (
        ("ix_pipeline_executions_status", "pipeline_executions"),
        ("ix_pipeline_executions_pipeline", "pipeline_executions"),
        ("ix_pipeline_executions_workspace", "pipeline_executions"),
    ):
        op.drop_index(index, table_name=table)
    op.drop_table("pipeline_executions")
    op.drop_index("ix_pipeline_approvals_workspace", table_name="pipeline_approvals")
    op.drop_index("ix_pipeline_approvals_version", table_name="pipeline_approvals")
    op.drop_table("pipeline_approvals")
    op.drop_table("pipeline_review_resolutions")
