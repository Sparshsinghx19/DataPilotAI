"""create llm_usage_events (workspace-scoped AI usage metering)

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-27 00:00:02.000000+00:00

Additive only.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_usage_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("token_source", sa.String(length=16), nullable=True),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'succeeded', 'failed', 'abandoned')",
            name=op.f("ck_llm_usage_events_status_valid"),
        ),
        sa.CheckConstraint(
            "token_source IS NULL OR token_source IN ('reported', 'estimated', 'unavailable')",
            name=op.f("ck_llm_usage_events_token_source_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_llm_usage_events_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_llm_usage_events_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_usage_events")),
    )
    op.create_index(
        "ix_llm_usage_events_workspace_created", "llm_usage_events", ["workspace_id", "created_at"]
    )
    op.create_index(
        "ix_llm_usage_events_workspace_status", "llm_usage_events", ["workspace_id", "status"]
    )


def downgrade() -> None:
    op.drop_index("ix_llm_usage_events_workspace_status", table_name="llm_usage_events")
    op.drop_index("ix_llm_usage_events_workspace_created", table_name="llm_usage_events")
    op.drop_table("llm_usage_events")
