"""enforce workspace tenancy on every tenant-owned table

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-27 00:00:01.000000+00:00

Non-destructive, backward-compatible data migration:

1. Add nullable ``workspace_id`` (and ``created_by_user_id`` where meaningful).
2. If any pre-tenancy rows exist, create the fixed *legacy* workspace (no members) and assign
   every existing row to it. Children inherit the workspace of their parent. Nothing is
   deleted or moved; storage keys stay valid.
3. Set ``NOT NULL``, add foreign keys, composite same-workspace foreign keys, per-workspace
   unique constraints and ``(workspace_id, ...)`` indexes. The global checksum uniqueness is
   replaced by ``UNIQUE (workspace_id, checksum_sha256)``.

Legacy rows stay invisible to every user until an operator grants access explicitly with
``uv run python -m app.cli grant-legacy --email <owner>``. Vectors written before this
migration carry no ``workspace_id`` and are never returned by scoped queries; run
``uv run python -m app.cli reindex-all`` to rebuild them.

Downgrade drops only the added constraints, indexes and columns. It restores the global
checksum uniqueness, which fails (safely, in a transaction) if two workspaces hold the same
file; resolve that manually before downgrading.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEGACY_WORKSPACE_ID = "00000000-0000-4000-8000-00000000a11c"
_ROOT_TABLES = ("datasets", "knowledge_documents", "knowledge_conversations")


def _add_owner_columns(table: str) -> None:
    op.add_column(table, sa.Column("workspace_id", sa.Uuid(), nullable=True))
    op.add_column(table, sa.Column("created_by_user_id", sa.Uuid(), nullable=True))


def upgrade() -> None:
    # 1. Nullable columns.
    for table in _ROOT_TABLES:
        _add_owner_columns(table)
    op.add_column("document_chunks", sa.Column("workspace_id", sa.Uuid(), nullable=True))
    op.add_column("knowledge_messages", sa.Column("workspace_id", sa.Uuid(), nullable=True))

    # 2. Backfill pre-tenancy rows into the member-less legacy workspace. Plain SQL (no
    #    Python branching on query results) so offline ``--sql`` output is identical. The
    #    workspace row is created only if pre-tenancy rows exist; constant SQL, no user input.
    any_rows = " OR ".join(
        f"EXISTS (SELECT 1 FROM {table})"  # noqa: S608
        for table in _ROOT_TABLES
    )
    op.execute(
        "INSERT INTO workspaces (id, name, slug, is_personal, created_at) "
        f"SELECT CAST('{LEGACY_WORKSPACE_ID}' AS uuid), 'Legacy workspace', 'legacy', false, now() "
        f"WHERE {any_rows} ON CONFLICT (id) DO NOTHING"
    )
    for table in _ROOT_TABLES:
        op.execute(
            f"UPDATE {table} SET workspace_id = CAST('{LEGACY_WORKSPACE_ID}' AS uuid) "  # noqa: S608
            "WHERE workspace_id IS NULL"
        )
    op.execute(
        "UPDATE document_chunks c SET workspace_id = d.workspace_id "
        "FROM knowledge_documents d WHERE c.document_id = d.id AND c.workspace_id IS NULL"
    )
    op.execute(
        "UPDATE knowledge_messages m SET workspace_id = c.workspace_id "
        "FROM knowledge_conversations c "
        "WHERE m.conversation_id = c.id AND m.workspace_id IS NULL"
    )

    # 3. Enforce.
    for table in (*_ROOT_TABLES, "document_chunks", "knowledge_messages"):
        op.alter_column(table, "workspace_id", nullable=False)
    for table in _ROOT_TABLES:
        op.create_foreign_key(
            f"fk_{table}_workspace_id_workspaces",
            table,
            "workspaces",
            ["workspace_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_foreign_key(
            f"fk_{table}_created_by_user_id_users",
            table,
            "users",
            ["created_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )

    # Composite-FK targets.
    op.create_unique_constraint(
        "uq_knowledge_documents_workspace_id_id", "knowledge_documents", ["workspace_id", "id"]
    )
    op.create_unique_constraint(
        "uq_knowledge_conversations_workspace_id_id",
        "knowledge_conversations",
        ["workspace_id", "id"],
    )

    # Children may only reference a parent of the same workspace.
    op.drop_constraint(
        "fk_document_chunks_document_id_knowledge_documents", "document_chunks", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_document_chunks_workspace_document",
        "document_chunks",
        "knowledge_documents",
        ["workspace_id", "document_id"],
        ["workspace_id", "id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(
        "fk_knowledge_messages_conversation_id_knowledge_conversations",
        "knowledge_messages",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_knowledge_messages_workspace_conversation",
        "knowledge_messages",
        "knowledge_conversations",
        ["workspace_id", "conversation_id"],
        ["workspace_id", "id"],
        ondelete="CASCADE",
    )

    # Per-workspace dedupe replaces the global (cross-tenant) one.
    op.drop_constraint(
        "uq_knowledge_documents_checksum_sha256", "knowledge_documents", type_="unique"
    )
    op.create_unique_constraint(
        "uq_knowledge_documents_workspace_checksum",
        "knowledge_documents",
        ["workspace_id", "checksum_sha256"],
    )

    op.create_index("ix_datasets_workspace_created", "datasets", ["workspace_id", "created_at"])
    op.create_index(
        "ix_knowledge_documents_workspace_created",
        "knowledge_documents",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_knowledge_documents_workspace_status", "knowledge_documents", ["workspace_id", "status"]
    )
    op.create_index(
        "ix_knowledge_conversations_workspace_creator_updated",
        "knowledge_conversations",
        ["workspace_id", "created_by_user_id", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_knowledge_conversations_workspace_creator_updated",
        table_name="knowledge_conversations",
    )
    op.drop_index("ix_knowledge_documents_workspace_status", table_name="knowledge_documents")
    op.drop_index("ix_knowledge_documents_workspace_created", table_name="knowledge_documents")
    op.drop_index("ix_datasets_workspace_created", table_name="datasets")

    op.drop_constraint(
        "uq_knowledge_documents_workspace_checksum", "knowledge_documents", type_="unique"
    )
    op.create_unique_constraint(
        "uq_knowledge_documents_checksum_sha256", "knowledge_documents", ["checksum_sha256"]
    )

    op.drop_constraint(
        "fk_knowledge_messages_workspace_conversation", "knowledge_messages", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_knowledge_messages_conversation_id_knowledge_conversations",
        "knowledge_messages",
        "knowledge_conversations",
        ["conversation_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(
        "fk_document_chunks_workspace_document", "document_chunks", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_document_chunks_document_id_knowledge_documents",
        "document_chunks",
        "knowledge_documents",
        ["document_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "uq_knowledge_conversations_workspace_id_id", "knowledge_conversations", type_="unique"
    )
    op.drop_constraint(
        "uq_knowledge_documents_workspace_id_id", "knowledge_documents", type_="unique"
    )

    op.drop_column("knowledge_messages", "workspace_id")
    op.drop_column("document_chunks", "workspace_id")
    for table in _ROOT_TABLES:
        op.drop_constraint(f"fk_{table}_created_by_user_id_users", table, type_="foreignkey")
        op.drop_constraint(f"fk_{table}_workspace_id_workspaces", table, type_="foreignkey")
        op.drop_column(table, "created_by_user_id")
        op.drop_column(table, "workspace_id")
