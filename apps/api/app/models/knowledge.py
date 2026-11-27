"""Knowledge Assistant ORM models: documents, canonical chunks, conversations, messages.

PostgreSQL is the source of truth. ChromaDB holds only derived vectors and can be rebuilt
from ``document_chunks``.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON, Uuid

from app.db.base import Base
from app.knowledge.types import DOCUMENT_STATUSES

JSONType = JSON().with_variant(JSONB, "postgresql")


def _now() -> datetime:
    return datetime.now(UTC)


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _workspace_fk() -> Mapped[UUID]:
    return mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )


def _creator_fk() -> Mapped[UUID | None]:
    return mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class KnowledgeDocument(Base):
    """An uploaded document and its ingestion lifecycle state."""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in_list(DOCUMENT_STATUSES)})", name="status_valid"),
        # Target of the composite (workspace_id, document_id) FK from document_chunks.
        UniqueConstraint("workspace_id", "id", name="uq_knowledge_documents_workspace_id_id"),
        # Duplicate detection is per workspace: no cross-tenant existence oracle.
        UniqueConstraint(
            "workspace_id", "checksum_sha256", name="uq_knowledge_documents_workspace_checksum"
        ),
        Index("ix_knowledge_documents_workspace_created", "workspace_id", "created_at"),
        Index("ix_knowledge_documents_workspace_status", "workspace_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = _workspace_fk()
    created_by_user_id: Mapped[UUID | None] = _creator_fk()
    name: Mapped[str] = mapped_column(String(255), nullable=False, doc="Display name.")
    original_filename: Mapped[str] = mapped_column(
        String(255), nullable=False, doc="Sanitised client filename (display only)."
    )
    storage_key: Mapped[str] = mapped_column(
        String(512), nullable=False, unique=True, doc="Relative storage key; never returned."
    )
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_extension: Mapped[str] = mapped_column(String(16), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="Duplicate-upload detection (per workspace)."
    )
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extraction_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="uploaded", index=True)
    error_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True, doc="Sanitised failure code; never raw exception text."
    )
    error_stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        server_default=func.now(),
        onupdate=_now,
    )

    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="DocumentChunk.chunk_index",
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("status", "uploaded")
        kwargs.setdefault("chunk_count", 0)
        kwargs.setdefault("created_at", _now())
        kwargs.setdefault("updated_at", _now())
        super().__init__(**kwargs)

    def __repr__(self) -> str:
        return f"<KnowledgeDocument id={self.id} status={self.status!r}>"


class DocumentChunk(Base):
    """Canonical chunk text and citation coordinates. ``id`` doubles as the vector id."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_document_index"),
        # Composite FK: a chunk can only belong to a document of the same workspace.
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["knowledge_documents.workspace_id", "knowledge_documents.id"],
            ondelete="CASCADE",
            name="fk_document_chunks_workspace_document",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, doc="Denormalised from the document."
    )
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_path: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(255), nullable=False)
    vector_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    document: Mapped[KnowledgeDocument] = relationship(back_populates="chunks")

    def __repr__(self) -> str:
        return (
            f"<DocumentChunk id={self.id} document_id={self.document_id} index={self.chunk_index}>"
        )


class KnowledgeConversation(Base):
    """Private to its creator inside the workspace."""

    __tablename__ = "knowledge_conversations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_knowledge_conversations_workspace_id_id"),
        Index(
            "ix_knowledge_conversations_workspace_creator_updated",
            "workspace_id",
            "created_by_user_id",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = _workspace_fk()
    created_by_user_id: Mapped[UUID | None] = _creator_fk()
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        server_default=func.now(),
        onupdate=_now,
        index=True,
    )

    messages: Mapped[list["KnowledgeMessage"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="KnowledgeMessage.created_at",
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("created_at", _now())
        kwargs.setdefault("updated_at", _now())
        super().__init__(**kwargs)


class KnowledgeMessage(Base):
    """A conversation turn. Assistant messages keep the exact citations they were shown with."""

    __tablename__ = "knowledge_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="role_valid"),
        ForeignKeyConstraint(
            ["workspace_id", "conversation_id"],
            ["knowledge_conversations.workspace_id", "knowledge_conversations.id"],
            ondelete="CASCADE",
            name="fk_knowledge_messages_workspace_conversation",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, doc="Denormalised from the conversation."
    )
    conversation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str | None] = mapped_column(
        String(32), nullable=True, doc="Assistant only: answered | insufficient_context."
    )
    citations: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType, nullable=True)
    retrieval_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now(), index=True
    )

    conversation: Mapped[KnowledgeConversation] = relationship(back_populates="messages")

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("created_at", _now())
        super().__init__(**kwargs)
