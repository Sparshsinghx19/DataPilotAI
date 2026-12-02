"""Compiled pipeline artifacts (Milestone 4).

One row per (immutable plan version, target, compiler version): compilation is deterministic, so
re-compiling returns the existing artifact instead of storing a duplicate. The package itself is
in object storage under a server-generated ``ws/<workspace>/artifacts/...`` key.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base
from app.models.pipeline import JSONType

ARTIFACT_TARGETS = ("pandas", "sql", "pyspark", "yaml")


def _now() -> datetime:
    return datetime.now(UTC)


class PipelineArtifact(Base):
    __tablename__ = "pipeline_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "pipeline_version_id",
            "target",
            "compiler_version",
            name="uq_pipeline_artifacts_version_target_compiler",
        ),
        CheckConstraint("target IN ('pandas', 'sql', 'pyspark', 'yaml')", name="target_valid"),
        CheckConstraint("status IN ('compiled', 'review_required')", name="status_valid"),
        ForeignKeyConstraint(
            ["workspace_id", "pipeline_id"],
            ["pipelines.workspace_id", "pipelines.id"],
            ondelete="CASCADE",
            name="fk_pipeline_artifacts_workspace_pipeline",
        ),
        Index("ix_pipeline_artifacts_workspace", "workspace_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pipeline_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("pipeline_versions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    target: Mapped[str] = mapped_column(String(16), nullable=False)
    compiler_version: Mapped[str] = mapped_column(String(32), nullable=False)
    spec_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    requires_review: Mapped[bool] = mapped_column(Boolean, nullable=False)
    files: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False)
    warnings: Mapped[list[str]] = mapped_column(JSONType, nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    package_key: Mapped[str] = mapped_column(String(512), nullable=False)
    package_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    package_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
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
