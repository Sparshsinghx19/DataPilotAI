"""Workspace usage and quota contract (Milestone 2.5C). All values are measured, never
estimated; counts come from the workspace's own rows."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class Meter(BaseModel):
    used: int
    limit: int


class AIUsage(BaseModel):
    requests_today: Meter
    tokens_this_month: Meter = Field(
        description="Prompt + completion tokens reported by the provider this UTC month."
    )
    requests_this_month: int
    requests_without_token_counts: int = Field(
        description="Calls this month whose provider reported no token counts (not estimated)."
    )
    in_flight: Meter = Field(description="Concurrent AI calls running now / allowed.")
    day_resets_at: datetime
    month_resets_at: datetime


class RateLimitInfo(BaseModel):
    bucket: str
    limit: int
    window_seconds: int


class WorkspaceUsageResponse(BaseModel):
    workspace_id: UUID
    storage_bytes: Meter
    datasets: Meter
    documents: Meter
    indexed_chunks: Meter
    ingestion_in_progress: Meter
    ai: AIUsage
    max_dataset_upload_bytes: int
    max_document_upload_bytes: int
    rate_limits: list[RateLimitInfo]


class ExternalAIConsentResponse(BaseModel):
    """Whether document excerpts may be sent to the configured AI provider for this workspace."""

    external_provider: bool = Field(
        description="True when the AI model is operated by a third party (consent required)."
    )
    provider_label: str | None
    llm_configured: bool
    consent_available: bool = Field(
        default=True,
        description="False when the deployment never sends document content to its AI provider "
        "(answers stay retrieval-only; consent cannot be turned on).",
    )
    enabled: bool = Field(description="AI-generated answers and policy-aware planning are on.")
    consented_at: datetime | None
    can_change: bool


class ExternalAIConsentRequest(BaseModel):
    enabled: bool
