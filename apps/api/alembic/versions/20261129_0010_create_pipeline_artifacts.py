"""create pipeline_artifacts (Milestone 4 compiler)

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-29 00:00:00.000000+00:00

Additive only. Artifacts follow their pipeline's workspace (composite FK) and are deleted with
their plan version.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.JSONB(astext_type=sa.Text()), nullable=False)


def upgrade() -> None:
    op.create_table(
        "pipeline_artifacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("target", sa.String(length=16), nullable=False),
        sa.Column("compiler_version", sa.String(length=32), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("requires_review", sa.Boolean(), nullable=False),
        _json("files"),
        _json("warnings"),
        _json("manifest"),
        sa.Column("package_key", sa.String(length=512), nullable=False),
        sa.Column("package_sha256", sa.String(length=64), nullable=False),
        sa.Column("package_bytes", sa.BigInteger(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "target IN ('pandas', 'sql', 'pyspark', 'yaml')",
            name=op.f("ck_pipeline_artifacts_target_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('compiled', 'review_required')",
            name=op.f("ck_pipeline_artifacts_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            ondelete="CASCADE",
            name="fk_pipeline_artifacts_workspace_pipeline",
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_version_id"],
            ["pipeline_versions.id"],
            ondelete="CASCADE",
            name=op.f("fk_pipeline_artifacts_pipeline_version_id_pipeline_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="SET NULL",
            name=op.f("fk_pipeline_artifacts_created_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_artifacts")),
        sa.UniqueConstraint(
            "pipeline_version_id",
            "target",
            "compiler_version",
            name="uq_pipeline_artifacts_version_target_compiler",
        ),
    )
    op.create_index(
        "ix_pipeline_artifacts_workspace", "pipeline_artifacts", ["workspace_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_artifacts_workspace", table_name="pipeline_artifacts")
    op.drop_table("pipeline_artifacts")
