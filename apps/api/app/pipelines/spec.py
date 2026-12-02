"""PipelineSpec v1.1 — the declarative pipeline contract (docs/pipeline-specification.md).

v1.1 replaces the v1.0 ``quality.max_rejected_ratio`` threshold with an explicit pipeline-level
failure policy (``quality.failure_policy``). v1.0 documents keep parsing, hashing and compiling
exactly as before (the legacy ``Quality`` model), so historical versions keep their behaviour.

Strict Pydantic models: ``extra="forbid"`` everywhere, closed enums, a discriminated union on
``op`` for steps, bounded sizes. A spec is data, never code: there is no field that can carry
Python, shell, SQL fragments or filesystem paths. Identifiers are validated by pattern here and
quoted by the compiler (M4); values are bound parameters.

Schema-flow checks that need the dataset (columns exist at each step, type compatibility) live
in ``app.pipelines.validation`` because they depend on runtime context.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

SPEC_VERSION = "1.1"  # written by the planner for new plans
SPEC_VERSIONS: tuple[str, ...] = ("1.0", "1.1")
MAX_STEPS = 100
MAX_COLUMNS = 500
MAX_SPEC_BYTES = 256 * 1024

DataType = Literal["string", "integer", "decimal", "float", "boolean", "date", "timestamp"]
NUMERIC_TYPES: frozenset[str] = frozenset({"integer", "decimal", "float"})
ORDERABLE_TYPES: frozenset[str] = NUMERIC_TYPES | {"date", "timestamp"}
OnFailure = Literal["reject_row", "fail_pipeline"]

ColumnName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_ ]{0,127}$")]
StepId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
PipelineName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{2,63}$")]
SqlIdentifier = Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]{0,62}$")]
# Literal values in params: scalars only (bound as parameters; never interpolated).
Scalar = Annotated[str, StringConstraints(max_length=1000)] | int | float | bool
ColumnList = Annotated[list[ColumnName], Field(min_length=1, max_length=MAX_COLUMNS)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def _unique(values: list[str], what: str) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError(f"{what} must not contain duplicates")
    return values


# --------------------------------------------------------------------------------------------
# Steps (allowlist v1). Each model is one operation; ``op`` is the discriminator.
# --------------------------------------------------------------------------------------------


class _Step(StrictModel):
    id: StepId
    description: Annotated[str, StringConstraints(max_length=500)] | None = None


class SelectColumnsParams(StrictModel):
    columns: ColumnList

    @field_validator("columns")
    @classmethod
    def _columns_unique(cls, columns: list[str]) -> list[str]:
        return _unique(columns, "columns")


class SelectColumnsStep(_Step):
    op: Literal["select_columns"]
    params: SelectColumnsParams


class RenameColumnsParams(StrictModel):
    mapping: Annotated[dict[ColumnName, ColumnName], Field(min_length=1, max_length=MAX_COLUMNS)]

    @field_validator("mapping")
    @classmethod
    def _targets_unique(cls, mapping: dict[str, str]) -> dict[str, str]:
        _unique(list(mapping.values()), "rename targets")
        return mapping


class RenameColumnsStep(_Step):
    op: Literal["rename_columns"]
    params: RenameColumnsParams


class RemoveDuplicatesParams(StrictModel):
    subset: Annotated[list[ColumnName], Field(min_length=1, max_length=MAX_COLUMNS)] | None = None
    keep: Literal["first", "last"] = "first"


class RemoveDuplicatesStep(_Step):
    op: Literal["remove_duplicates"]
    params: RemoveDuplicatesParams


class HandleMissingParams(StrictModel):
    columns: ColumnList
    strategy: Literal["drop_row", "fill_constant", "fill_mean", "fill_median", "fill_mode"]
    value: Scalar | None = None

    @model_validator(mode="after")
    def _value_rules(self) -> HandleMissingParams:
        if self.strategy == "fill_constant" and self.value is None:
            raise ValueError("value is required for strategy fill_constant")
        if self.strategy != "fill_constant" and self.value is not None:
            raise ValueError("value is only allowed for strategy fill_constant")
        return self


class HandleMissingStep(_Step):
    op: Literal["handle_missing"]
    params: HandleMissingParams


class CastTypesParams(StrictModel):
    casts: Annotated[dict[ColumnName, DataType], Field(min_length=1, max_length=MAX_COLUMNS)]
    on_error: Literal["reject_row", "fail_pipeline", "set_null"] = "reject_row"


class CastTypesStep(_Step):
    op: Literal["cast_types"]
    params: CastTypesParams


class TrimWhitespaceParams(StrictModel):
    columns: ColumnList


class TrimWhitespaceStep(_Step):
    op: Literal["trim_whitespace"]
    params: TrimWhitespaceParams


Operator = Literal["eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "is_null", "not_null"]


class FilterCondition(StrictModel):
    column: ColumnName
    operator: Operator
    value: Scalar | Annotated[list[Scalar], Field(min_length=1, max_length=1000)] | None = None

    @model_validator(mode="after")
    def _value_shape(self) -> FilterCondition:
        if self.operator in {"is_null", "not_null"}:
            if self.value is not None:
                raise ValueError(f"operator {self.operator} takes no value")
        elif self.operator in {"in", "not_in"}:
            if not isinstance(self.value, list):
                raise ValueError(f"operator {self.operator} requires a list value")
        elif self.value is None or isinstance(self.value, list):
            raise ValueError(f"operator {self.operator} requires a single value")
        return self


class FilterRowsParams(StrictModel):
    conditions: Annotated[list[FilterCondition], Field(min_length=1, max_length=50)]
    combine: Literal["and", "or"] = "and"


class FilterRowsStep(_Step):
    op: Literal["filter_rows"]
    params: FilterRowsParams


class ValidateNotNullParams(StrictModel):
    columns: ColumnList
    on_failure: OnFailure = "reject_row"


class ValidateNotNullStep(_Step):
    op: Literal["validate_not_null"]
    params: ValidateNotNullParams


class ValidateRangeParams(StrictModel):
    column: ColumnName
    min: int | float | None = None
    max: int | float | None = None
    inclusive: bool = True
    on_failure: OnFailure = "reject_row"

    @model_validator(mode="after")
    def _bounds(self) -> ValidateRangeParams:
        if self.min is None and self.max is None:
            raise ValueError("at least one of min or max is required")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min must not exceed max")
        return self


class ValidateRangeStep(_Step):
    op: Literal["validate_range"]
    params: ValidateRangeParams


class ValidateUniqueParams(StrictModel):
    columns: ColumnList
    on_failure: OnFailure = "reject_row"


class ValidateUniqueStep(_Step):
    op: Literal["validate_unique"]
    params: ValidateUniqueParams


class ValidateAllowedValuesParams(StrictModel):
    column: ColumnName
    values: Annotated[list[Scalar], Field(min_length=1, max_length=1000)]
    on_failure: OnFailure = "reject_row"


class ValidateAllowedValuesStep(_Step):
    op: Literal["validate_allowed_values"]
    params: ValidateAllowedValuesParams


Step = Annotated[
    SelectColumnsStep
    | RenameColumnsStep
    | RemoveDuplicatesStep
    | HandleMissingStep
    | CastTypesStep
    | TrimWhitespaceStep
    | FilterRowsStep
    | ValidateNotNullStep
    | ValidateRangeStep
    | ValidateUniqueStep
    | ValidateAllowedValuesStep,
    Field(discriminator="op"),
]
SUPPORTED_OPS: tuple[str, ...] = (
    "select_columns",
    "rename_columns",
    "remove_duplicates",
    "handle_missing",
    "cast_types",
    "trim_whitespace",
    "filter_rows",
    "validate_not_null",
    "validate_range",
    "validate_unique",
    "validate_allowed_values",
)


# --------------------------------------------------------------------------------------------
# Document sections
# --------------------------------------------------------------------------------------------


class Metadata(StrictModel):
    name: PipelineName
    description: Annotated[str, StringConstraints(max_length=2000)] = ""
    owner: Annotated[str, StringConstraints(max_length=320)] | None = None
    tags: Annotated[
        list[Annotated[str, StringConstraints(max_length=64)]], Field(max_length=20)
    ] = []
    source_requirement: Annotated[str, StringConstraints(max_length=8000)]
    generated_by: Literal["llm", "user"]


class CsvOptions(StrictModel):
    delimiter: Literal[",", ";", "\t", "|"] = ","
    header: bool = True
    encoding: Literal["utf-8", "latin-1"] = "utf-8"


class CsvSource(StrictModel):
    type: Literal["csv"]
    dataset_id: str  # a registered dataset UUID; never a path
    options: CsvOptions = CsvOptions()


class SchemaOnlySource(StrictModel):
    """A source known only by its schema (manual definition or metadata file). It carries no
    dataset id and no location, so nothing can read records from it: code generation and
    execution must first bind the plan to a registered dataset (``bound_dataset_id``)."""

    type: Literal["schema_only"]
    schema_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,119}$")]
    origin: Literal["manual", "metadata_file"]


Source = Annotated[CsvSource | SchemaOnlySource, Field(discriminator="type")]


class ColumnSpec(StrictModel):
    name: ColumnName
    type: DataType
    nullable: bool


class InputSchema(StrictModel):
    columns: Annotated[list[ColumnSpec], Field(min_length=1, max_length=MAX_COLUMNS)]


class PostgresOutput(StrictModel):
    """Write to an admin-registered connection; credentials never appear in the spec."""

    type: Literal["postgres"]
    connection_id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{1,63}$")]
    schema_name: SqlIdentifier = Field(default="public", alias="schema")
    table: SqlIdentifier
    mode: Literal["append", "replace", "fail_if_exists"] = "append"

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class ManagedDatasetOutput(StrictModel):
    """Write the result as a new dataset in the same workspace's managed storage."""

    type: Literal["managed_dataset"]
    dataset_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,119}$")]
    format: Literal["csv"] = "csv"


Output = Annotated[PostgresOutput | ManagedDatasetOutput, Field(discriminator="type")]


class Quality(StrictModel):
    """Spec v1.0 (legacy) quality section: the run fails when more than ``max_rejected_ratio``
    of the input rows are rejected. Kept unchanged so historical versions behave as recorded."""

    max_rejected_ratio: float = Field(default=0.05, ge=0, le=1)
    rejected_rows_output: bool = True


FailurePolicyMode = Literal[
    "reject_and_continue", "reject_and_warn", "reject_and_fail_above_threshold", "strict"
]
FAILURE_POLICY_MODES: tuple[str, ...] = (
    "reject_and_continue",
    "reject_and_warn",
    "reject_and_fail_above_threshold",
    "strict",
)
THRESHOLD_MODES: frozenset[str] = frozenset({"reject_and_warn", "reject_and_fail_above_threshold"})
# The pseudo step id a policy reference uses to back the pipeline-level failure policy.
QUALITY_POLICY_REF = "quality"


class QualityPolicy(StrictModel):
    """Spec v1.1 quality section: row-level outcomes come from the steps (``on_failure`` /
    ``on_error``); this section only decides whether the run as a whole succeeds, warns or fails
    (docs/pipeline-specification.md §Data quality and failure policy).

    ``rejection_threshold_percent`` (warn / fail modes only): 0-100 with at most two decimal
    places. It is applied in integer basis points: the threshold is exceeded when
    ``rejected * 10000 > rows_read * basis_points``, i.e. when more than
    ``floor(rows_read * basis_points / 10000)`` rows are rejected."""

    failure_policy: FailurePolicyMode = "reject_and_continue"
    rejection_threshold_percent: float | None = Field(default=None, ge=0, le=100)
    rejected_rows_output: bool = True

    @field_validator("rejection_threshold_percent", mode="before")
    @classmethod
    def _no_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("rejection_threshold_percent must be a number")
        return value

    @model_validator(mode="after")
    def _threshold_rules(self) -> QualityPolicy:
        pct = self.rejection_threshold_percent
        if self.failure_policy in THRESHOLD_MODES:
            if pct is None:
                raise ValueError(f"{self.failure_policy} requires rejection_threshold_percent")
            exponent = Decimal(repr(float(pct))).normalize().as_tuple().exponent
            if not isinstance(exponent, int) or exponent < -2:
                raise ValueError("rejection_threshold_percent allows at most two decimal places")
        elif pct is not None:
            raise ValueError(
                f"{self.failure_policy} has no rejection threshold; omit "
                "rejection_threshold_percent"
            )
        return self

    @property
    def threshold_basis_points(self) -> int | None:
        """The threshold in hundredths of a percent (exact; 5.25 % -> 525)."""
        if self.rejection_threshold_percent is None:
            return None
        return int(Decimal(repr(float(self.rejection_threshold_percent))) * 100)


class Execution(StrictModel):
    engine: Literal["pandas"] = "pandas"
    timeout_seconds: int = Field(default=600, ge=1, le=3600)
    memory_mb: int = Field(default=1024, ge=128, le=8192)
    cpu: float = Field(default=1.0, ge=0.25, le=4)


class PolicyReference(StrictModel):
    """A requirement taken from an enterprise policy source, built server-side from what was
    actually given to the model; the model only chooses which source applies.

    ``origin="document"`` (ids ``S1``..): a retrieved chunk of an indexed workspace document.
    ``origin="provided"`` (ids ``P1``..): a sanitized policy note supplied with the request (no
    document upload); ``document_name`` holds the note title and there is no document/chunk id.
    """

    source_id: Annotated[str, StringConstraints(pattern=r"^[SP][0-9]{1,2}$")]
    origin: Literal["document", "provided"] = "document"
    document_id: str | None = None
    document_name: Annotated[str, StringConstraints(max_length=255)]
    chunk_id: str | None = None
    page_number: int | None = None
    section: Annotated[str, StringConstraints(max_length=500)] | None = None
    excerpt: Annotated[str, StringConstraints(max_length=1500)]
    requirement: Annotated[str, StringConstraints(max_length=500)]
    applied_in_steps: Annotated[list[StepId], Field(max_length=MAX_STEPS)] = []

    @model_validator(mode="after")
    def _origin_shape(self) -> PolicyReference:
        document = self.origin == "document"
        if document != self.source_id.startswith("S"):
            raise ValueError("document sources use S ids; provided policy notes use P ids")
        if document and (self.document_id is None or self.chunk_id is None):
            raise ValueError("document references need document_id and chunk_id")
        if not document and (self.document_id is not None or self.chunk_id is not None):
            raise ValueError("provided policy notes have no document_id or chunk_id")
        return self


class PipelineSpec(StrictModel):
    # Absent means 1.0: documents written before versioning keep their original meaning.
    spec_version: Literal["1.0", "1.1"] = "1.0"
    metadata: Metadata
    source: Source
    schema_: InputSchema = Field(alias="schema")
    steps: Annotated[list[Step], Field(min_length=1, max_length=MAX_STEPS)]
    output: Output
    # v1.0: legacy ``Quality``; v1.1: ``QualityPolicy`` (chosen by spec_version, see below).
    quality: Annotated[Quality | QualityPolicy, Field(union_mode="left_to_right")] = Quality()
    execution: Execution = Execution()
    policy_references: Annotated[list[PolicyReference], Field(max_length=20)] = []
    assumptions: Annotated[
        list[Annotated[str, StringConstraints(max_length=500)]], Field(max_length=20)
    ] = []
    warnings: Annotated[
        list[Annotated[str, StringConstraints(max_length=500)]], Field(max_length=20)
    ] = []

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _quality_for_version(cls, data: Any) -> Any:
        """Parse ``quality`` with the model of the document's spec_version (a missing section
        takes that version's default), never by guessing from its shape."""
        if not isinstance(data, dict):
            return data
        version = data.get("spec_version", "1.0")
        quality = data.get("quality")
        model: type[StrictModel] = QualityPolicy if version == "1.1" else Quality
        if quality is None:
            return {**data, "quality": model()}
        if (
            model is QualityPolicy
            and isinstance(quality, dict)
            and "failure_policy" not in quality
            and "max_rejected_ratio" not in quality
        ):
            # Make the v1.1 default explicit so the union cannot pick the legacy model.
            return {**data, "quality": {**quality, "failure_policy": "reject_and_continue"}}
        return data

    @model_validator(mode="after")
    def _structure(self) -> PipelineSpec:
        _unique([step.id for step in self.steps], "step ids")
        expected = QualityPolicy if self.spec_version == "1.1" else Quality
        if not isinstance(self.quality, expected):
            raise ValueError(f"spec_version {self.spec_version} requires its own quality section")
        if self.spec_version == "1.1" and QUALITY_POLICY_REF in {s.id for s in self.steps}:
            raise ValueError(f"step id '{QUALITY_POLICY_REF}' is reserved in spec 1.1")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json", by_alias=True),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class SourceBindingError(ValueError):
    """Raised when code generation or execution is attempted on a schema-only plan."""


def bound_dataset_id(spec: PipelineSpec) -> str:
    """The registered dataset a spec reads. The only sanctioned way for later stages (M4
    compiler, M6 execution, any preview) to resolve input data; schema-only plans are refused."""
    if not isinstance(spec.source, CsvSource):
        raise SourceBindingError(
            "This plan was built from a schema only; bind it to a registered dataset first."
        )
    return spec.source.dataset_id


def spec_size_ok(document: Any) -> bool:
    return len(json.dumps(document, default=str).encode("utf-8")) <= MAX_SPEC_BYTES
