"""Contracts of the data intelligence layer.

Everything here is aggregate metadata: counts, ratios, column names, relationship descriptions.
No model holds a record or a sample value, so a report can be cached, returned to the browser
and summarised for planning without leaking row content. (Composite separators are the one
value-derived string; they are restricted to at most three non-alphanumeric characters.)

Evidence ``basis`` keeps three things apart that must never be conflated:

* ``record_verified``  a relationship checked row by row on the analysed rows (see coverage);
* ``statistical``      an association (correlation, outlier fences): never proof of semantics;
* ``metadata``         declared statistics of a schema-only source (nothing was inspected);
* ``name_heuristic``   column names only: an unverified hypothesis.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ANALYSIS_VERSION = "1.1.0"

Basis = Literal["record_verified", "statistical", "metadata", "name_heuristic"]
Level = Literal["high", "medium", "low"]
Severity = Literal["info", "low", "medium", "high"]
Objective = Literal[
    "general_cleaning", "sales_analysis", "forecasting", "reporting", "ml_features", "custom"
]
OBJECTIVES: tuple[str, ...] = (
    "general_cleaning",
    "sales_analysis",
    "forecasting",
    "reporting",
    "ml_features",
    "custom",
)
FindingKind = Literal[
    "derived_composite",
    "composite_name_unconfirmed",
    "duplicate_column",
    "equivalent_encoding",
    "functional_dependency",
    "constant_column",
    "near_constant_column",
    "high_correlation",
    "arithmetic_relationship",
    "semantic_type",
    "non_iso_dates",
    "suspicious_dates",
    "outliers",
    "negative_values",
    "out_of_range_percentage",
    "missing_values",
    "co_missing",
    "mostly_missing",
    "duplicate_rows",
    "whitespace_padding",
    "inconsistent_case",
    "target_leakage",
]
Semantic = Literal[
    "date_text",
    "timestamp_text",
    "identifier",
    "code",
    "currency",
    "percentage",
    "categorical",
    "boolean_text",
    "free_text",
    "measure",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(_Model):
    label: Annotated[str, Field(max_length=120)]
    value: str | int | float | bool | None


class Coverage(_Model):
    method: Literal["all_rows", "systematic_sample", "partial_scan", "metadata", "names_only"]
    rows_total: int | None
    rows_analyzed: int
    sampled: bool


class DataFinding(_Model):
    id: Annotated[str, Field(max_length=200)]
    kind: FindingKind
    title: Annotated[str, Field(max_length=300)]
    columns: list[str]
    related: list[str] = []
    basis: Basis
    severity: Severity
    confidence: Level
    evidence: list[Evidence] = []
    coverage: Coverage
    limitations: list[str] = []
    suggested_action: Annotated[str, Field(max_length=400)]
    details: dict[str, Any] = {}


class ColumnProfile(_Model):
    name: str
    type: str
    semantic: Semantic | None = None
    semantic_basis: Basis | None = None
    null_pct: float | None = None
    distinct: int | None = None


class IntelligenceReport(_Model):
    analysis_version: str = ANALYSIS_VERSION
    source_kind: Literal["dataset", "schema"]
    source_name: str
    schema_fingerprint: str
    dataset_checksum: str | None = None
    budget_key: str | None = None
    rows_total: int | None
    rows_analyzed: int
    sampled: bool
    sampling: Annotated[str, Field(max_length=300)]
    complete: bool
    incomplete: list[str] = []
    budget: dict[str, Any] = {}
    resources: dict[str, Any] = {}
    completeness_pct: float | None = None
    columns: list[ColumnProfile]
    findings: list[DataFinding]

    def finding(self, finding_id: str) -> DataFinding | None:
        return next((f for f in self.findings if f.id == finding_id), None)


# --------------------------------------------------------------------------------------------
# Recommendations
# --------------------------------------------------------------------------------------------

Consequence = Literal[
    "drop_column", "remove_rows", "filter_rows", "impute", "change_type", "constraint", "modify"
]


class Effect(_Model):
    """What choosing an option does to the plan, built by code (never by a model)."""

    steps: list[dict[str, Any]] = []
    drop_columns: list[str] = []


class RecommendationOption(_Model):
    value: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")]
    label: Annotated[str, Field(max_length=200)]
    description: Annotated[str, Field(max_length=400)] | None = None
    effect: Effect = Effect()


class Recommendation(_Model):
    id: Annotated[str, Field(pattern=r"^rec_[a-z0-9_]{1,60}$")]
    kind: Literal["transformation", "advisory"]
    title: Annotated[str, Field(max_length=300)]
    finding_ids: list[str]
    columns: list[str]
    discovered: Annotated[str, Field(max_length=600)]
    why: Annotated[str, Field(max_length=600)]
    evidence: list[str] = []
    action: Annotated[str, Field(max_length=400)]
    impact: Annotated[str, Field(max_length=400)]
    information_loss: Annotated[str, Field(max_length=400)] | None = None
    requires_approval: bool
    consequences: list[Consequence] = []
    supported: bool = True
    unsupported_reason: Annotated[str, Field(max_length=400)] | None = None
    priority: int = Field(ge=1, le=5)  # 1 = most important for the objective
    relevance: Level
    basis: Basis
    confidence: Level
    limitations: list[str] = []
    schema_change: dict[str, Any] = {}
    options: list[RecommendationOption] = []


class RecommendationSet(_Model):
    objective: Objective
    objective_source: Literal["explicit", "inferred", "default"]
    target_column: str | None = None
    recommendations: list[Recommendation]
    report: IntelligenceReport
