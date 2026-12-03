"""Dataset ORM model."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON, Uuid

from app.db.base import Base


class Dataset(Base):
    """Represents an ingested or registered dataset and its profiled metadata.

    The actual file content is stored in local or object storage under ``storage_key``,
    never directly in PostgreSQL.
    """

    __tablename__ = "datasets"
    __table_args__ = (Index("ix_datasets_workspace_created", "workspace_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        doc="Owning workspace; every query is scoped by it.",
    )
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        index=True,
        doc="Human-readable name for the dataset.",
    )
    original_filename: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        doc="Original filename uploaded by the user.",
    )
    storage_key: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        unique=True,
        doc="Relative storage key. Internal absolute paths are never stored.",
    )
    file_extension: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="csv",
        doc="File extension without leading dot (e.g. 'csv').",
    )
    content_type: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default="text/csv",
        doc="MIME type of the uploaded file.",
    )
    file_size_bytes: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        doc="Total file size in bytes.",
    )
    checksum_sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        doc="Hex-encoded SHA-256 checksum of the uploaded file for integrity verification.",
    )
    row_count: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
        default=None,
        doc="Total row count, populated after profiling.",
    )
    column_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="Total column count, populated after profiling.",
    )
    schema_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=True,
        default=None,
        doc="Inferred column names, types, nullability, and sample values.",
    )
    quality_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=True,
        default=None,
        doc="Quality summary: null percentages, distinct counts, duplicates, coercion errors.",
    )
    intelligence: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=True,
        default=None,
        doc="Cached M4.1 data intelligence report (aggregates only; keyed by analysis version, "
        "budget and checksum, recomputed when stale).",
    )
    source_execution_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("pipeline_executions.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
        unique=True,
        default=None,
        doc="M6 provenance: the pipeline execution whose output this dataset was saved from.",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        index=True,
        doc="Timestamp (UTC) when the dataset was registered.",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        onupdate=lambda: datetime.now(UTC),
        doc="Timestamp (UTC) when the dataset or its profile was last updated.",
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("file_extension", "csv")
        kwargs.setdefault("content_type", "text/csv")
        kwargs.setdefault("created_at", datetime.now(UTC))
        kwargs.setdefault("updated_at", datetime.now(UTC))
        super().__init__(**kwargs)

    def __repr__(self) -> str:
        return f"<Dataset id={self.id} name={self.name!r} storage_key={self.storage_key!r}>"
