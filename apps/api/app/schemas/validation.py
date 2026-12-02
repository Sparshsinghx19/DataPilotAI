"""Validation and readiness API contract (Milestone 5)."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

Outcome = Literal[
    "ready_for_approval",
    "review_required",
    "validation_failed",
    "insufficient_evidence",
    "unsupported",
]


class ValidationReportResponse(BaseModel):
    id: UUID
    pipeline_id: UUID
    version: int
    outcome: Outcome
    ready: bool = Field(
        description="ready_for_approval and not stale. Readiness is not approval (M6)."
    )
    stale: bool = Field(description="The report's bindings no longer match the current state.")
    stale_reasons: list[str]
    cached: bool = Field(description="An existing report with matching bindings was returned.")
    spec_hash: str
    validator_version: str
    compiler_version: str
    policy_context_hash: str
    created_at: datetime
    report: dict[str, Any] = Field(
        description="checks, summary, requirements[], policies[], issues[], synthetic, targets, "
        "impact, artifacts, metrics, limitations (docs/validation.md)."
    )


class ValidationHistoryItem(BaseModel):
    id: UUID
    version: int
    outcome: Outcome
    created_at: datetime
    validator_version: str
    compiler_version: str
    stale: bool
    summary: dict[str, Any]


class ValidationHistoryResponse(BaseModel):
    items: list[ValidationHistoryItem]
