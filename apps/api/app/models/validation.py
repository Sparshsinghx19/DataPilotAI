"""Pipeline validation reports (Milestone 5).

Immutable rows, one per validation run, bound to the exact version, spec hash, validator
version, compiler version and policy-context digest they were computed for. A report whose
bindings no longer match the current state is stale and can never authorise anything.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.pipeline import JSONType

OUTCOMES = (
    "ready_for_approval",
    "review_required",
    "validation_failed",
    "insufficient_evidence",
    "unsupported",
)


def _now() -> datetime:
    return datetime.now(UTC)


class PipelineValidationReport(Base):
    __tablename__ = "pipeline_validation_reports"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('ready_for_approval', 'review_required', 'validation_failed', "
            "'insufficient_evidence', 'unsupported')",
            name="outcome_valid",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            ondelete="CASCADE",
            name="fk_pipeline_validation_reports_workspace_pipeline",
        ),
        Index("ix_pipeline_validation_reports_version", "pipeline_version_id", "created_at"),
        Index("ix_pipeline_validation_reports_workspace", "workspace_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("pipeline_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    validator_version: Mapped[str] = mapped_column(String(32), nullable=False)
    compiler_version: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("created_at", _now())
        super().__init__(**kwargs)
