"""pgvector knowledge store and external AI consent (Milestone 8)

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-07 09:00:00.000000+00:00

Additive:

- ``workspaces.external_ai_consent_at`` / ``external_ai_consent_by``: when a workspace member
  opted in to sending document excerpts and policy notes to an external LLM provider (NULL = not
  consented; revoking sets it back to NULL).
- ``knowledge_vectors`` and ``knowledge_vector_settings`` for ``VECTOR_BACKEND=pgvector``. They
  are created only where the ``vector`` extension is available (Neon, pgvector images); a server
  without it (the local Compose image) keeps using Chroma and skips them. To add them later,
  after installing the extension, run ``python -m app.knowledge.pgvector_setup`` (idempotent).

Downgrade drops the consent columns and the vector tables (vectors are rebuilt by re-indexing).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VECTOR_DDL = (
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE IF NOT EXISTS knowledge_vectors (
        vector_id text PRIMARY KEY,
        workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        document_id text NOT NULL,
        chunk_id text NOT NULL,
        embedding vector NOT NULL,
        metadata jsonb NOT NULL DEFAULT '{}'::jsonb
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_knowledge_vectors_workspace_document "
    "ON knowledge_vectors (workspace_id, document_id)",
    """
    CREATE TABLE IF NOT EXISTS knowledge_vector_settings (
        key text PRIMARY KEY,
        value text NOT NULL
    )
    """,
)


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("external_ai_consent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "external_ai_consent_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    if op.get_context().dialect.name != "postgresql":
        return
    if not op.get_context().as_sql:  # offline SQL scripts include the DDL for review
        available = (
            op.get_bind()
            .execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"))
            .first()
        )
        if available is None:
            return
    for statement in VECTOR_DDL:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_vector_settings")
    op.execute("DROP TABLE IF EXISTS knowledge_vectors")
    op.drop_column("workspaces", "external_ai_consent_by")
    op.drop_column("workspaces", "external_ai_consent_at")
