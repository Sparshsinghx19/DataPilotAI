"""clarification answers and the unsupported status (Milestone 3.1)

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28 20:00:00.000000+00:00

Additive: a new allowed status value and a JSONB column defaulting to an empty list.
Downgrade maps any 'unsupported' version back to 'invalid' before restoring the old constraint.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CK = "ck_pipeline_versions_status_valid"


def upgrade() -> None:
    op.drop_constraint(op.f(_CK), "pipeline_versions", type_="check")
    op.create_check_constraint(
        op.f(_CK),
        "pipeline_versions",
        "status IN ('valid', 'invalid', 'clarification_required', 'unsupported')",
    )
    op.add_column(
        "pipeline_versions",
        sa.Column(
            "clarification_answers",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("pipeline_versions", "clarification_answers")
    op.execute("UPDATE pipeline_versions SET status = 'invalid' WHERE status = 'unsupported'")
    op.execute("UPDATE pipelines SET latest_status = 'invalid' WHERE latest_status = 'unsupported'")
    op.drop_constraint(op.f(_CK), "pipeline_versions", type_="check")
    op.create_check_constraint(
        op.f(_CK), "pipeline_versions", "status IN ('valid', 'invalid', 'clarification_required')"
    )
