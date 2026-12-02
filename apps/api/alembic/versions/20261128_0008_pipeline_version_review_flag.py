"""pipeline_versions.requires_review (Milestone 3 readiness gate)

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28 18:00:00.000000+00:00

Additive only; existing versions default to false. A version is flagged when a revision removed or
weakened a policy-backed constraint of its baseline version and kept it after one correction.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipeline_versions",
        sa.Column("requires_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("pipeline_versions", "requires_review")
