"""Pipeline planning API contract (Milestone 3)."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.intelligence.models import Objective, RecommendationSet
from app.pipelines import quality as quality_policy
from app.pipelines.clarify import ClarificationAnswer, ClarificationQuestion, as_questions
from app.pipelines.sources import PolicyNoteInput, PolicyNotes, SchemaSourceInput, SourceKind
from app.pipelines.spec import ColumnName, PipelineSpec, QualityPolicy

PlanStatus = Literal["valid", "invalid", "clarification_required", "unsupported"]


class _SourceChoice(BaseModel):
    """Exactly one planning source: a registered dataset or a schema-only source."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: UUID | None = Field(default=None, description="A registered dataset.")
    schema_source: SchemaSourceInput | None = Field(
        default=None,
        description="Schema-only source (manual schema or datapilot.schema.v1 metadata file); "
        "no records are uploaded or needed.",
    )
    document_ids: list[UUID] | None = Field(
        default=None, max_length=20, description="Limit policy retrieval to these documents."
    )
    use_policies: bool = Field(default=True, description="Retrieve indexed enterprise documents.")
    policy_notes: PolicyNotes = Field(
        default_factory=list,
        description="Sanitized policy text supplied without uploading documents (cited as P1..).",
    )

    @model_validator(mode="after")
    def _one_source(self) -> "_SourceChoice":
        if (self.dataset_id is None) == (self.schema_source is None):
            raise ValueError("Provide exactly one of dataset_id or schema_source.")
        return self


class PlanRequest(_SourceChoice):
    requirement: str = Field(min_length=1, max_length=8000)
    objective: Objective | None = Field(
        default=None,
        description="Business objective for recommendations; inferred from the requirement "
        "when omitted (M4.1).",
    )
    target_column: ColumnName | None = Field(
        default=None, description="Prediction target for ML feature preparation (M4.1)."
    )
    failure_policy: QualityPolicy | None = Field(
        default=None,
        description="Pipeline-level data quality and failure policy (spec 1.1 quality section). "
        "Omitted: reject_and_continue, unless a cited policy source requires stricter.",
    )


class RecommendationsRequest(_SourceChoice):
    """Data intelligence for a planning source (M4.1). No inference, nothing stored except the
    dataset's analysis cache."""

    requirement: str | None = Field(default=None, max_length=8000)
    objective: Objective | None = None
    target_column: ColumnName | None = None


class IntelligenceResponse(RecommendationSet):
    cached: bool = Field(description="True when the dataset analysis came from the cache.")


class ContextPreviewRequest(_SourceChoice):
    """Validate a source (e.g. a metadata file) and show what planning would send to the model.
    With ``requirement`` the response includes the exact initial messages."""

    requirement: str | None = Field(default=None, min_length=1, max_length=8000)


class PreviewMessage(BaseModel):
    role: str
    content: str


class PlanningProviderResponse(BaseModel):
    """Model-provider disclosure shown before any inference."""

    configured: bool
    provider: str | None
    model: str | None
    endpoint: dict[str, Any] = Field(
        description="scope: local | private | external | none; host only for external endpoints"
    )
    structured_output: str
    max_inference_attempts: int
    max_output_tokens: int


class SchemaColumnOut(BaseModel):
    name: str
    type: str
    nullable: bool


class ContextPreviewResponse(BaseModel):
    source_kind: SourceKind
    name: str
    row_count: int | None
    columns: list[SchemaColumnOut]
    schema_fingerprint: str
    dataset_context: str = Field(description="The exact dataset block the model receives.")
    disclosure: dict[str, Any]
    messages: list[PreviewMessage] | None = Field(
        default=None,
        description="With a requirement: the exact system and user messages of the first "
        "planning request (same builder as planning).",
    )
    prompt_sha256: str | None = Field(
        default=None, description="Equals planning.prompt_sha256 of a plan with the same input."
    )
    policy_sources: list[dict[str, Any]] = Field(default_factory=list)


class ReviseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_version: int = Field(ge=1, description="The version this revision is based on.")
    instruction: str | None = Field(default=None, min_length=1, max_length=4000)
    answers: list[ClarificationAnswer] | None = Field(
        default=None,
        max_length=20,
        description="Answers to the base version's clarification questions (resumes planning).",
    )
    requirement: str | None = Field(default=None, min_length=1, max_length=8000)
    document_ids: list[UUID] | None = Field(default=None, max_length=20)
    use_policies: bool = True
    schema_source: SchemaSourceInput | None = Field(
        default=None, description="Schema-only pipelines: replace the schema for this revision."
    )
    policy_notes: list[PolicyNoteInput] | None = Field(
        default=None, max_length=5, description="Omit to reuse the base version's policy notes."
    )
    failure_policy: QualityPolicy | None = Field(
        default=None,
        description="Change the pipeline-level failure policy. Alone (no instruction or "
        "answers) it creates a new version deterministically, without a model call.",
    )

    @model_validator(mode="after")
    def _instruction_or_answers(self) -> "ReviseRequest":
        if self.instruction is None and not self.answers and self.failure_policy is None:
            raise ValueError("Provide an instruction, clarification answers or a failure policy.")
        return self


class PipelineSummary(BaseModel):
    id: UUID
    name: str
    source_kind: SourceKind
    dataset_id: UUID | None
    latest_version: int
    latest_status: PlanStatus | None
    created_at: datetime
    updated_at: datetime


class Finding(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    path: str
    message: str


class PipelineVersionResponse(BaseModel):
    id: UUID
    pipeline_id: UUID
    version: int
    status: PlanStatus
    requirement: str
    revision_instruction: str | None
    source_kind: SourceKind
    dataset_id: UUID | None
    dataset_snapshot: dict[str, Any]
    schema_fingerprint: str
    document_ids: list[str]
    policy_notes: list[dict[str, Any]]
    spec: dict[str, Any] | None = Field(
        description="Valid plans: the validated PipelineSpec. Invalid: the rejected draft."
    )
    spec_hash: str | None
    findings: list[Finding]
    policy_citations: list[dict[str, Any]]
    clarification_questions: list[ClarificationQuestion]
    clarification_answers: list[dict[str, Any]] = []
    planning: dict[str, Any]
    requires_review: bool = Field(
        default=False,
        description="A revision removed or weakened a policy-backed constraint of the baseline "
        "version and kept it after one correction; must be reviewed before approval (M6).",
    )
    created_by_user_id: UUID | None
    created_at: datetime
    failure_policy: dict[str, Any] | None = Field(
        default=None,
        description="Valid plans: the configured failure policy and, for a known profiled row "
        "count, the exact rejected-row limit (a configured limit, never an estimate of invalid "
        "rows). rows_basis is null for schema-only sources (decided at runtime).",
    )

    @model_validator(mode="after")
    def _failure_policy_summary(self) -> "PipelineVersionResponse":
        if self.status == "valid" and self.spec is not None and self.failure_policy is None:
            try:
                spec = PipelineSpec.model_validate(self.spec)
            except ValueError:
                return self
            rows = self.dataset_snapshot.get("row_count")
            known = rows if self.source_kind == "dataset" and isinstance(rows, int) else None
            self.failure_policy = quality_policy.summary(spec.quality, known)
        return self

    @field_validator("clarification_questions", mode="before")
    @classmethod
    def _legacy_questions(cls, value: Any) -> Any:
        return as_questions(value) if isinstance(value, list) else value


class PlanResponse(BaseModel):
    pipeline: PipelineSummary
    version: PipelineVersionResponse


class PipelineListResponse(BaseModel):
    items: list[PipelineSummary]
    total: int
    limit: int
    offset: int


class VersionListResponse(BaseModel):
    items: list[PipelineVersionResponse]
    total: int


class PipelineDetailResponse(BaseModel):
    pipeline: PipelineSummary
    latest: PipelineVersionResponse | None
