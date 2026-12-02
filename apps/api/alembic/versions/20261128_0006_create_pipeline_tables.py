"""create pipelines and pipeline_versions (Milestone 3 planning)

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28 00:00:00.000000+00:00

Additive only. Versions are immutable rows; the composite FK keeps every version in the same
workspace as its pipeline.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _json(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.JSONB(astext_type=sa.Text()), nullable=False)


def upgrade() -> None:
    op.create_table(
        "pipelines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("latest_version", sa.Integer(), nullable=False),
        sa.Column("latest_status", sa.String(length=32), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_pipelines_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_pipelines_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_pipelines_dataset_id_datasets"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipelines")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_pipelines_workspace_id_id"),
    )
    op.create_index("ix_pipelines_workspace_updated", "pipelines", ["workspace_id", "updated_at"])

    op.create_table(
        "pipeline_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("requirement", sa.Text(), nullable=False),
        sa.Column("revision_instruction", sa.Text(), nullable=True),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        _json("dataset_snapshot"),
        sa.Column("schema_fingerprint", sa.String(length=64), nullable=False),
        _json("document_ids"),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("spec_hash", sa.String(length=64), nullable=True),
        _json("findings"),
        _json("policy_citations"),
        _json("clarification_questions"),
        _json("planning"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        _ts("created_at"),
        sa.CheckConstraint(
            "status IN ('valid', 'invalid', 'clarification_required')",
            name=op.f("ck_pipeline_versions_status_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_pipeline_versions_version_positive")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            name="fk_pipeline_versions_workspace_pipeline",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_pipeline_versions_dataset_id_datasets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_pipeline_versions_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_versions")),
        sa.UniqueConstraint("pipeline_id", "version", name="uq_pipeline_versions_pipeline_version"),
    )
    op.create_index(
        "ix_pipeline_versions_workspace_pipeline",
        "pipeline_versions",
        ["workspace_id", "pipeline_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_versions_workspace_pipeline", table_name="pipeline_versions")
    op.drop_table("pipeline_versions")
    op.drop_index("ix_pipelines_workspace_updated", table_name="pipelines")
    op.drop_table("pipelines")
