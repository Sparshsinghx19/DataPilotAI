"""create pipeline_validation_reports (Milestone 5 validation and readiness)

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-03 12:00:00.000000+00:00

Additive only. Immutable validation reports bound to a plan version, its spec hash, the
validator and compiler versions and the policy-context digest. Workspace-scoped through the
composite foreign key to pipelines; deleted with the version or pipeline.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pipeline_validation_reports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("validator_version", sa.String(length=32), nullable=False),
        sa.Column("compiler_version", sa.String(length=32), nullable=False),
        sa.Column("policy_context_hash", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "outcome IN ('ready_for_approval', 'review_required', 'validation_failed', "
            "'insufficient_evidence', 'unsupported')",
            name=op.f("ck_pipeline_validation_reports_outcome_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            name="fk_pipeline_validation_reports_workspace_pipeline",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_version_id"],
            ["pipeline_versions.id"],
            name=op.f("fk_pipeline_validation_reports_pipeline_version_id_pipeline_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_pipeline_validation_reports_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_validation_reports")),
    )
    op.create_index(
        "ix_pipeline_validation_reports_version",
        "pipeline_validation_reports",
        ["pipeline_version_id", "created_at"],
    )
    op.create_index(
        "ix_pipeline_validation_reports_workspace",
        "pipeline_validation_reports",
        ["workspace_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_validation_reports_workspace", "pipeline_validation_reports")
    op.drop_index("ix_pipeline_validation_reports_version", "pipeline_validation_reports")
    op.drop_table("pipeline_validation_reports")
