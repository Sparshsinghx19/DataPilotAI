"""Pipelines and immutable specification versions (Milestone 3).

A pipeline is a workspace-owned identity; every plan or revision appends an immutable
``pipeline_versions`` row (never updated). ``status`` distinguishes valid plans from invalid
drafts and clarification requests, so an invalid specification is never stored as valid.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON, Uuid

from app.db.base import Base

JSONType = JSON().with_variant(JSONB, "postgresql")
VERSION_STATUSES = ("valid", "invalid", "clarification_required", "unsupported")
SOURCE_KINDS = ("dataset", "schema")


def _now() -> datetime:
    return datetime.now(UTC)


class Pipeline(Base):
    __tablename__ = "pipelines"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_pipelines_workspace_id_id"),
        Index("ix_pipelines_workspace_updated", "workspace_id", "updated_at"),
        CheckConstraint("source_kind IN ('dataset', 'schema')", name="source_kind_valid"),
        CheckConstraint(
            "source_kind = 'dataset' OR dataset_id IS NULL", name="schema_source_has_no_dataset"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    dataset_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    source_kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="dataset",
        server_default="dataset",
        doc="'schema': planned from schema metadata only; never bound to records.",
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latest_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("latest_version", 0)
        kwargs.setdefault("source_kind", "dataset")
        kwargs.setdefault("created_at", _now())
        kwargs.setdefault("updated_at", _now())
        super().__init__(**kwargs)


class PipelineVersion(Base):
    __tablename__ = "pipeline_versions"
    __table_args__ = (
        UniqueConstraint("pipeline_id", "version", name="uq_pipeline_versions_pipeline_version"),
        CheckConstraint(
            "status IN ('valid', 'invalid', 'clarification_required', 'unsupported')",
            name="status_valid",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("source_kind IN ('dataset', 'schema')", name="source_kind_valid"),
        CheckConstraint(
            "source_kind = 'dataset' OR dataset_id IS NULL", name="schema_source_has_no_dataset"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            ondelete="CASCADE",
            name="fk_pipeline_versions_workspace_pipeline",
        ),
        Index("ix_pipeline_versions_workspace_pipeline", "workspace_id", "pipeline_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    requirement: Mapped[str] = mapped_column(Text, nullable=False)
    revision_instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="dataset", server_default="dataset"
    )
    dataset_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    dataset_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    schema_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    document_ids: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    policy_notes: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default="[]",
        doc="Sanitized policy notes supplied with the request (P1..Pn).",
    )
    spec: Mapped[dict[str, Any] | None] = mapped_column(
        JSONType, nullable=True, doc="The validated spec (valid) or the rejected draft (invalid)."
    )
    spec_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    policy_citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    clarification_questions: Mapped[list[Any]] = mapped_column(
        JSONType, nullable=False, default=list, doc="Structured questions (legacy: strings)."
    )
    clarification_answers: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default="[]",
        doc="Answers to the base version's clarification questions that produced this version.",
    )
    planning: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, doc="Trace: nodes, attempts, LLM calls, tokens, latency."
    )
    requires_review: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        doc="A policy-backed constraint of the baseline version was removed or weakened.",
    )
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("created_at", _now())
        kwargs.setdefault("source_kind", "dataset")
        kwargs.setdefault("policy_notes", [])
        kwargs.setdefault("requires_review", False)
        kwargs.setdefault("clarification_answers", [])
        super().__init__(**kwargs)
