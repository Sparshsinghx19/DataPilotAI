"""AI usage metering (Milestone 2.5C). One row per LLM call, workspace-scoped.

Rows are created as ``pending`` reservations *before* the provider is called (quota and
concurrency checks count them), then completed with what the provider actually reported.
Token counts are never invented: ``token_source`` says whether they were reported by the
provider, estimated (never for billing), or unavailable.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base

USAGE_STATUSES = ("pending", "succeeded", "failed", "abandoned")
TOKEN_SOURCES = ("reported", "estimated", "unavailable")


def _now() -> datetime:
    return datetime.now(UTC)


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class LLMUsageEvent(Base):
    __tablename__ = "llm_usage_events"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in_list(USAGE_STATUSES)})", name="status_valid"),
        CheckConstraint(
            f"token_source IS NULL OR token_source IN ({_in_list(TOKEN_SOURCES)})",
            name="token_source_valid",
        ),
        Index("ix_llm_usage_events_workspace_created", "workspace_id", "created_at"),
        Index("ix_llm_usage_events_workspace_status", "workspace_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reserved_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, doc="Held against the token quota while pending."
    )
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("id", uuid4())
        kwargs.setdefault("created_at", _now())
        kwargs.setdefault("reserved_tokens", 0)
        super().__init__(**kwargs)
