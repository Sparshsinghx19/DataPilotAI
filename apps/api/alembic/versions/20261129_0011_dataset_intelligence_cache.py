"""add datasets.intelligence (Milestone 4.1 data intelligence cache)

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-29 12:00:00.000000+00:00

Additive only. A nullable JSONB cache of the deterministic record-level analysis of a dataset,
keyed inside the document by analysis version, budget and file checksum (stale entries are
recomputed, never served). It lives on the workspace-scoped dataset row, so it is deleted with
the dataset and can never be read across workspaces.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "datasets",
        sa.Column("intelligence", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("datasets", "intelligence")
