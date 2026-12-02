"""schema-only planning sources and policy notes (Milestone 3, privacy-first planning)

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28 12:00:00.000000+00:00

Additive only. ``source_kind`` defaults to 'dataset' so existing rows keep their meaning; a
schema-only pipeline or version can never reference a dataset row (check constraint), which keeps
it away from raw-data preview and execution paths at the database level.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("pipelines", "pipeline_versions")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "source_kind", sa.String(length=16), server_default="dataset", nullable=False
            ),
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_source_kind_valid"), table, "source_kind IN ('dataset', 'schema')"
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_schema_source_has_no_dataset"),
            table,
            "source_kind = 'dataset' OR dataset_id IS NULL",
        )
    op.add_column(
        "pipeline_versions",
        sa.Column(
            "policy_notes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("pipeline_versions", "policy_notes")
    for table in reversed(_TABLES):
        op.drop_constraint(op.f(f"ck_{table}_schema_source_has_no_dataset"), table, type_="check")
        op.drop_constraint(op.f(f"ck_{table}_source_kind_valid"), table, type_="check")
        op.drop_column(table, "source_kind")
