"""Deterministic planning validation (docs/pipeline-specification.md §5).

Simulates the column set through every step in order, so a column renamed or removed by an
earlier step cannot be referenced later, and checks operation/type compatibility, the source
dataset snapshot, the destination and policy references. No AI involved.

Findings use paths like ``steps[2].params.columns[0]``. Any ``error`` makes the plan invalid;
invalid plans are never stored as valid (M5 adds execution/security validation).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from app.pipelines.spec import (
    NUMERIC_TYPES,
    ORDERABLE_TYPES,
    QUALITY_POLICY_REF,
    CastTypesStep,
    CsvSource,
    FilterRowsStep,
    HandleMissingStep,
    PipelineSpec,
    PostgresOutput,
    RemoveDuplicatesStep,
    RenameColumnsStep,
    SelectColumnsStep,
    TrimWhitespaceStep,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
    spec_size_ok,
)

Severity = Literal["error", "warning"]


class Finding(BaseModel):
    severity: Severity
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class ColumnState:
    type: str
    nullable: bool


@dataclass(frozen=True)
class DatasetSnapshot:
    """Planning input schema. ``kind="dataset"``: a registered dataset (``dataset_id`` set);
    ``kind="schema"``: a schema-only source with no records anywhere (``dataset_id`` is None)."""

    dataset_id: str | None
    name: str
    columns: tuple[tuple[str, str, bool], ...]  # (name, spec type, nullable)
    row_count: int | None
    fingerprint: str
    kind: Literal["dataset", "schema"] = "dataset"
    origin: str | None = None  # schema-only: "manual" | "metadata_file"


# Legal casts: (from, to). Anything can become a string; strings can be parsed into anything.
_NUMERIC_CASTS = {(a, b) for a in NUMERIC_TYPES for b in NUMERIC_TYPES}
_LEGAL_CASTS = (
    {(t, "string") for t in ("integer", "decimal", "float", "boolean", "date", "timestamp")}
    | {("string", t) for t in ("integer", "decimal", "float", "boolean", "date", "timestamp")}
    | _NUMERIC_CASTS
    | {("boolean", "integer"), ("integer", "boolean"), ("date", "timestamp"), ("timestamp", "date")}
)


def cast_allowed(source: str, target: str) -> bool:
    return source == target or (source, target) in _LEGAL_CASTS


def _value_fits(column_type: str, value: Any) -> bool:
    if value is None:
        return True
    if column_type in NUMERIC_TYPES:
        if isinstance(value, bool):
            return False
        if column_type == "integer":
            return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
        return isinstance(value, int | float)
    if column_type == "boolean":
        return isinstance(value, bool)
    if column_type in {"date", "timestamp"}:
        return isinstance(value, str)  # ISO strings; parsed by the engine (M4/M6)
    return isinstance(value, str | int | float | bool)


class _Flow:
    def __init__(self, snapshot: DatasetSnapshot) -> None:
        self.columns: dict[str, ColumnState] = {
            name: ColumnState(type_, nullable) for name, type_, nullable in snapshot.columns
        }
        self.findings: list[Finding] = []
        self.gone: dict[str, str] = {}  # column -> why it no longer exists
        self.step_id = ""

    def error(self, code: str, path: str, message: str) -> None:
        self.findings.append(Finding(severity="error", code=code, path=path, message=message))

    def warn(self, code: str, path: str, message: str) -> None:
        self.findings.append(Finding(severity="warning", code=code, path=path, message=message))

    def missing(self, name: str, path: str) -> None:
        available = ", ".join(sorted(self.columns)[:30]) or "(none)"
        why = f" It was {self.gone[name]}." if name in self.gone else ""
        self.error(
            "unknown_column",
            path,
            f"Column '{name}' does not exist at this step.{why} Available: {available}.",
        )

    def require(self, names: Iterable[str], path: str) -> list[str]:
        present: list[str] = []
        for index, name in enumerate(names):
            if name in self.columns:
                present.append(name)
            else:
                self.missing(name, f"{path}[{index}]")
        return present

    def require_one(self, name: str, path: str) -> bool:
        if name in self.columns:
            return True
        self.missing(name, path)
        return False


def validate_spec(
    spec: PipelineSpec,
    snapshot: DatasetSnapshot,
    *,
    allowed_connections: Sequence[str],
) -> list[Finding]:
    flow = _Flow(snapshot)

    if not spec_size_ok(spec.model_dump(mode="json", by_alias=True)):
        flow.error("spec_too_large", "", "The specification exceeds 256 KB.")
    if isinstance(spec.source, CsvSource):
        if snapshot.kind != "dataset" or spec.source.dataset_id != snapshot.dataset_id:
            flow.error(
                "dataset_mismatch", "source.dataset_id", "The source must be the selected dataset."
            )
    else:
        if snapshot.kind != "schema" or spec.source.schema_name != snapshot.name:
            flow.error(
                "source_mismatch", "source", "The source must be the provided schema-only source."
            )
        flow.warn(
            "schema_only_source",
            "source",
            "Planned from a schema only (no data). Bind it to a registered dataset with a "
            "matching schema before code generation or execution.",
        )
    declared = [(c.name, c.type, c.nullable) for c in spec.schema_.columns]
    if tuple(declared) != snapshot.columns:
        flow.error(
            "schema_mismatch",
            "schema.columns",
            "The declared schema does not match the dataset profile.",
        )

    for i, step in enumerate(spec.steps):
        flow.step_id = step.id
        _apply(flow, step, f"steps[{i}].params")

    if not flow.columns:
        flow.error("empty_output", "steps", "The pipeline removes every column.")

    if (
        isinstance(spec.output, PostgresOutput)
        and spec.output.connection_id not in allowed_connections
    ):
        flow.error(
            "destination_not_registered",
            "output.connection_id",
            f"Connection '{spec.output.connection_id}' is not a registered destination.",
        )

    step_ids = {step.id for step in spec.steps}
    seen_refs: set[tuple[str, str]] = set()
    for i, ref in enumerate(spec.policy_references):
        key = (ref.source_id, ref.requirement.casefold())
        if key in seen_refs:
            flow.warn(
                "duplicate_policy_reference",
                f"policy_references[{i}]",
                f"Source {ref.source_id} is cited twice for the same requirement.",
            )
        seen_refs.add(key)
        for j, step_id in enumerate(ref.applied_in_steps):
            if step_id == QUALITY_POLICY_REF and step_id not in step_ids:
                continue  # backs the pipeline-level failure policy, not a step
            if step_id not in step_ids:
                flow.error(
                    "invalid_policy_step",
                    f"policy_references[{i}].applied_in_steps[{j}]",
                    f"Step '{step_id}' does not exist.",
                )
    if not any(not isinstance(s, SelectColumnsStep | RenameColumnsStep) for s in spec.steps):
        flow.warn("no_quality_steps", "steps", "The pipeline has no cleaning or validation steps.")
    return flow.findings


def revision_changes(previous: dict[str, Any] | None, spec: PipelineSpec) -> list[Finding]:
    """Warnings for steps a revision removed or changed relative to the previous valid spec, so
    a reviewer sees regressions (e.g. a policy-required bound silently dropped) the schema
    validator cannot judge."""
    if not previous:
        return []
    before = {str(s.get("id")): s for s in previous.get("steps", []) if isinstance(s, dict)}
    after = {s.id: s.model_dump(mode="json") for s in spec.steps}
    findings: list[Finding] = []
    for step_id, old in before.items():
        new = after.get(step_id)
        if new is None:
            findings.append(
                Finding(
                    severity="warning",
                    code="revision_removed_step",
                    path="steps",
                    message=f"Step '{step_id}' ({old.get('op')}) was removed in this revision.",
                )
            )
        elif (new["op"], new["params"]) != (old.get("op"), old.get("params")):
            findings.append(
                Finding(
                    severity="warning",
                    code="revision_changed_step",
                    path=f"steps.{step_id}",
                    message=f"Step '{step_id}' was changed in this revision; review its "
                    "parameters against the requirement and cited policies.",
                )
            )
    return findings[:20]


# --------------------------------------------------------------------------------------------
# Revision integrity: policy-backed constraints must survive a revision
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MandatoryConstraint:
    """A step of the previous valid version that implements a cited policy requirement."""

    step: Any  # a Step model
    requirement: str
    source_id: str
    origin: str


def mandatory_constraints(previous: dict[str, Any] | None) -> list[MandatoryConstraint]:
    """Policy-backed steps of a previous valid spec (empty when there is none or it no longer
    parses, in which case nothing is claimed)."""
    if not previous:
        return []
    try:
        spec = PipelineSpec.model_validate(previous)
    except ValueError:
        return []
    steps = {s.id: s for s in spec.steps}
    found: list[MandatoryConstraint] = []
    for ref in spec.policy_references:
        for step_id in ref.applied_in_steps:
            if step_id in steps:
                found.append(
                    MandatoryConstraint(steps[step_id], ref.requirement, ref.source_id, ref.origin)
                )
    return found[:50]


_FAILURE_RANK = {"reject_row": 0, "fail_pipeline": 1}


def _failure_ok(old: Any, new: Any) -> bool:
    return _FAILURE_RANK.get(new.params.on_failure, 0) >= _FAILURE_RANK.get(
        old.params.on_failure, 0
    )


def _range_ok(old: ValidateRangeStep, new: ValidateRangeStep) -> bool:
    o, n = old.params, new.params
    if n.column != o.column or not _failure_ok(old, new):
        return False
    if o.min is not None and (n.min is None or n.min < o.min):
        return False
    if o.max is not None and (n.max is None or n.max > o.max):
        return False
    # An exclusive bound may only stay exclusive (or become strictly tighter).
    if not o.inclusive and n.inclusive:
        tighter_min = o.min is None or (n.min is not None and n.min > o.min)
        tighter_max = o.max is None or (n.max is not None and n.max < o.max)
        return tighter_min and tighter_max
    return True


def _preserved(old: Any, new_steps: Sequence[Any]) -> bool:
    """True when the new steps enforce the old constraint at least as strictly. Conservative:
    anything not provably equivalent or stricter counts as weakened."""
    if isinstance(old, ValidateRangeStep):
        return any(isinstance(n, ValidateRangeStep) and _range_ok(old, n) for n in new_steps)
    if isinstance(old, ValidateNotNullStep):
        return all(
            any(
                (
                    isinstance(n, ValidateNotNullStep)
                    and column in n.params.columns
                    and _failure_ok(old, n)
                )
                or (
                    isinstance(n, HandleMissingStep)
                    and n.params.strategy == "drop_row"
                    and column in n.params.columns
                    and old.params.on_failure == "reject_row"
                )
                for n in new_steps
            )
            for column in old.params.columns
        )
    if isinstance(old, ValidateUniqueStep):
        return any(
            isinstance(n, ValidateUniqueStep)
            and set(n.params.columns) <= set(old.params.columns)
            and _failure_ok(old, n)
            for n in new_steps
        )
    if isinstance(old, ValidateAllowedValuesStep):
        return any(
            isinstance(n, ValidateAllowedValuesStep)
            and n.params.column == old.params.column
            and set(map(str, n.params.values)) <= set(map(str, old.params.values))
            and _failure_ok(old, n)
            for n in new_steps
        )
    if isinstance(old, RemoveDuplicatesStep):
        if old.params.subset is None:
            return any(isinstance(n, RemoveDuplicatesStep) for n in new_steps)
        return any(
            isinstance(n, RemoveDuplicatesStep)
            and n.params.subset is not None
            and set(n.params.subset) <= set(old.params.subset)
            for n in new_steps
        )
    if isinstance(old, HandleMissingStep) and old.params.strategy == "drop_row":
        return all(
            any(
                (
                    isinstance(n, HandleMissingStep)
                    and n.params.strategy == "drop_row"
                    and column in n.params.columns
                )
                or (isinstance(n, ValidateNotNullStep) and column in n.params.columns)
                for n in new_steps
            )
            for column in old.params.columns
        )
    # Transformations (filters, casts, renames, selections, fills, trims): identical only.
    signature = (old.op, old.params.model_dump(mode="json"))
    return any((n.op, n.params.model_dump(mode="json")) == signature for n in new_steps)


def constraint_regressions(
    constraints: Sequence[MandatoryConstraint], spec: PipelineSpec
) -> list[Finding]:
    """Policy-backed constraints of the previous version that the new spec removes or weakens.

    This compares constraint strength only. It does not establish that either version complies
    with the policy (that is M5 scope)."""
    findings: list[Finding] = []
    seen: set[str] = set()
    for item in constraints:
        if item.step.id in seen or _preserved(item.step, spec.steps):
            continue
        seen.add(item.step.id)
        findings.append(
            Finding(
                severity="error",
                code="policy_constraint_weakened",
                path=f"steps.{item.step.id}",
                message=f"Step '{item.step.id}' ({item.step.op}) implemented the cited policy "
                f'requirement {item.source_id} "{item.requirement[:160]}" and is missing or '
                "weaker in this revision. Keep it with the same or stricter parameters unless "
                "the revision instruction explicitly asks to change it.",
            )
        )
    return findings[:20]


def output_columns(spec: PipelineSpec, snapshot: DatasetSnapshot) -> dict[str, ColumnState]:
    """Column set after the last step (assumes a spec that validated without errors)."""
    flow = _Flow(snapshot)
    for i, step in enumerate(spec.steps):
        _apply(flow, step, f"steps[{i}].params")
    return flow.columns


def _apply(flow: _Flow, step: Any, path: str) -> None:
    cols = flow.columns
    if isinstance(step, SelectColumnsStep):
        present = flow.require(step.params.columns, f"{path}.columns")
        for name in cols:
            if name not in present:
                flow.gone[name] = (
                    f"dropped by step '{flow.step_id}' (select_columns keeps only the listed "
                    "columns; put it last or include every column used later)"
                )
        flow.columns = {name: cols[name] for name in present}
    elif isinstance(step, RenameColumnsStep):
        applied: dict[str, str] = {}
        for source, target in step.params.mapping.items():
            if not flow.require_one(source, f"{path}.mapping.{source}"):
                continue
            # A target may reuse a name only if that column is itself renamed away here.
            if target != source and target in cols and target not in step.params.mapping:
                flow.error(
                    "column_collision",
                    f"{path}.mapping.{source}",
                    f"Renaming '{source}' to '{target}' collides with an existing column.",
                )
                continue
            applied[source] = target
        for source, target in applied.items():
            flow.gone[source] = f"renamed to '{target}' by step '{flow.step_id}'"
            flow.gone.pop(target, None)
        flow.columns = {applied.get(name, name): state for name, state in cols.items()}
    elif isinstance(step, RemoveDuplicatesStep):
        if step.params.subset is not None:
            flow.require(step.params.subset, f"{path}.subset")
    elif isinstance(step, HandleMissingStep):
        present = flow.require(step.params.columns, f"{path}.columns")
        strategy = step.params.strategy
        for name in present:
            ctype = cols[name].type
            if strategy in {"fill_mean", "fill_median"} and ctype not in NUMERIC_TYPES:
                flow.error(
                    "strategy_type_mismatch",
                    f"{path}.strategy",
                    f"{strategy} requires a numeric column; '{name}' is {ctype}.",
                )
            if strategy == "fill_constant" and not _value_fits(ctype, step.params.value):
                flow.error(
                    "value_type_mismatch",
                    f"{path}.value",
                    f"The fill value does not match the type of '{name}' ({ctype}).",
                )
            flow.columns[name] = ColumnState(ctype, False)
    elif isinstance(step, CastTypesStep):
        for name, target in step.params.casts.items():
            if not flow.require_one(name, f"{path}.casts.{name}"):
                continue
            source = cols[name].type
            if not cast_allowed(source, target):
                flow.error(
                    "illegal_cast",
                    f"{path}.casts.{name}",
                    f"Cannot cast '{name}' from {source} to {target}.",
                )
                continue
            nullable = cols[name].nullable or step.params.on_error == "set_null"
            flow.columns[name] = ColumnState(target, nullable)
    elif isinstance(step, TrimWhitespaceStep):
        for name in flow.require(step.params.columns, f"{path}.columns"):
            if cols[name].type != "string":
                flow.error(
                    "type_mismatch",
                    f"{path}.columns",
                    f"trim_whitespace needs a string column; '{name}' is {cols[name].type}.",
                )
    elif isinstance(step, FilterRowsStep):
        for k, cond in enumerate(step.params.conditions):
            cpath = f"{path}.conditions[{k}]"
            if not flow.require_one(cond.column, f"{cpath}.column"):
                continue
            ctype = cols[cond.column].type
            if cond.operator in {"gt", "gte", "lt", "lte"} and ctype not in ORDERABLE_TYPES:
                flow.error(
                    "operator_type_mismatch",
                    f"{cpath}.operator",
                    f"Operator {cond.operator} needs a numeric or date column; "
                    f"'{cond.column}' is {ctype}.",
                )
            values = cond.value if isinstance(cond.value, list) else [cond.value]
            if not all(_value_fits(ctype, v) for v in values):
                flow.error(
                    "value_type_mismatch",
                    f"{cpath}.value",
                    f"The filter value does not match the type of '{cond.column}' ({ctype}).",
                )
    elif isinstance(step, ValidateNotNullStep):
        for name in flow.require(step.params.columns, f"{path}.columns"):
            flow.columns[name] = ColumnState(cols[name].type, False)
    elif isinstance(step, ValidateRangeStep):
        name = step.params.column
        if flow.require_one(name, f"{path}.column"):
            ctype = cols[name].type
            if ctype not in NUMERIC_TYPES:
                flow.error(
                    "type_mismatch",
                    f"{path}.column",
                    f"validate_range needs a numeric column; '{name}' is {ctype}. Cast it first.",
                )
    elif isinstance(step, ValidateUniqueStep):
        flow.require(step.params.columns, f"{path}.columns")
    elif isinstance(step, ValidateAllowedValuesStep):
        name = step.params.column
        if flow.require_one(name, f"{path}.column"):
            ctype = cols[name].type
            if not all(_value_fits(ctype, v) for v in step.params.values):
                flow.error(
                    "value_type_mismatch",
                    f"{path}.values",
                    f"Allowed values do not match the type of '{name}' ({ctype}).",
                )


def has_errors(findings: Sequence[Finding]) -> bool:
    return any(f.severity == "error" for f in findings)
