"""Compare structured constraints with the actual PipelineSpec (M5 requirement coverage and
policy compliance share this checker).

Only the specification counts: an assumption or description mentioning an operation never
satisfies a constraint. Column references follow renames through the step list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.compiler.analysis import Analysis, StepContext
from app.pipelines import quality as quality_policy
from app.pipelines.spec import (
    CastTypesStep,
    FilterRowsStep,
    HandleMissingStep,
    PipelineSpec,
    QualityPolicy,
    RemoveDuplicatesStep,
    RenameColumnsStep,
    SelectColumnsStep,
    TrimWhitespaceStep,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
)
from app.validation.models import Constraint, CoverageItem

NUMERIC = {"integer", "decimal", "float"}


@dataclass
class Plan:
    spec: PipelineSpec
    analysis: Analysis
    # Set by the engine before preservation rules are checked: (op, input column) pairs that a
    # requirement, decision or policy explicitly asks for, and per step id the input columns
    # (or "*" for the whole step) whose row removal is backed by one.
    authorized: set[tuple[str, str]] = field(default_factory=set)
    traced: dict[str, set[str]] = field(default_factory=dict)
    # The previous immutable version a revision refers to ("the existing steps"); None for a
    # first version or when no earlier valid version exists.
    previous: Analysis | None = None

    def alias(self, column: str, upto: int | None = None) -> str:
        """The name an input column has before step ``upto`` (None: at the output)."""
        name = column
        for ctx in self.analysis.steps[: upto if upto is not None else len(self.analysis.steps)]:
            if isinstance(ctx.step, RenameColumnsStep) and name in ctx.step.params.mapping:
                name = ctx.step.params.mapping[name]
        return name

    def touching(self, column: str, *types: type) -> list[StepContext]:
        """Steps of the given types that act on the (renamed) column."""
        found = []
        for ctx in self.analysis.steps:
            if types and not isinstance(ctx.step, types):
                continue
            if self.alias(column, ctx.index) in _step_columns(ctx.step):
                found.append(ctx)
        return found

    @property
    def output(self) -> set[str]:
        return set(self.analysis.output_columns)


def _step_columns(step: Any) -> set[str]:
    p = step.params
    if isinstance(step, CastTypesStep):
        return set(p.casts)
    if isinstance(step, FilterRowsStep):
        return {c.column for c in p.conditions}
    if isinstance(step, ValidateRangeStep | ValidateAllowedValuesStep):
        return {p.column}
    if isinstance(step, RemoveDuplicatesStep):
        return set(p.subset or [])
    if isinstance(step, RenameColumnsStep):
        return set(p.mapping)
    return set(getattr(p, "columns", None) or [])


def _norm(value: Any) -> str:
    try:
        return str(Decimal(str(value)).normalize())
    except (InvalidOperation, ValueError):
        return str(value).strip()  # values compare case-sensitively in every target


def _item(
    c: Constraint,
    status: str,
    message: str,
    evidence: list[str] | None = None,
    code: str | None = None,
    suggestion: str | None = None,
) -> CoverageItem:
    return CoverageItem(
        constraint=c,
        status=status,
        message=message,
        evidence=evidence or [],
        code=code,
        suggestion=suggestion,
    )


def check(c: Constraint, plan: Plan) -> CoverageItem:
    if c.kind == "unparsed":
        return _item(
            c,
            "not_verifiable",
            "This instruction could not be turned into a checkable "
            "rule; a reviewer must confirm the plan implements it.",
            code="not_parsed",
        )
    if c.ambiguity and not c.columns and c.kind not in {"dedupe", "failure_policy", "filter"}:
        return _item(c, "ambiguous", f"Ambiguous: {c.ambiguity}.", code="ambiguous_reference")
    handler = _HANDLERS.get(c.kind)
    if handler is None:
        return _item(c, "unsupported", "No deterministic check exists for this rule.")
    item = handler(c, plan)
    if item.status == "satisfied" and c.kind in {"not_null", "range", "allowed_values"}:
        return _invalidated(item, plan) or item
    return item


def _invalidated(item: CoverageItem, plan: Plan) -> CoverageItem | None:
    """A rule enforced by a step can stop holding when a later step changes the column again:
    a cast with ``set_null`` reintroduces nulls after a not-null check; a later cast or fill
    changes values after a range or allowed-values check."""
    c = item.constraint
    col = c.columns[0]
    enforced = [ctx.index for ctx in plan.analysis.steps if ctx.step.id in item.evidence]
    if not enforced:
        return None
    last = max(enforced)
    for ctx in plan.analysis.steps[last + 1 :]:
        name = plan.alias(col, ctx.index)
        if name not in _step_columns(ctx.step):
            continue
        step = ctx.step
        if isinstance(step, CastTypesStep):
            before = ctx.before.get(name)
            changes = before is None or before.type != step.params.casts[name]
            if c.kind == "not_null" and step.params.on_error == "set_null" and changes:
                return _item(
                    c,
                    "violated",
                    f"{col} is checked for missing values by {', '.join(item.evidence)}, but the "
                    f"later step {step.id} turns values it cannot convert into null, so the "
                    "output can contain missing values again.",
                    [*item.evidence, step.id],
                    "invalidated_by_later_step",
                    f"Validate {col} after {step.id}, or remove the conversion.",
                )
            if c.kind != "not_null" and changes:
                return _item(
                    c,
                    "partially_satisfied",
                    f"{col} is checked by {', '.join(item.evidence)}, but the later step "
                    f"{step.id} converts it, so the rule is not re-checked on the final values.",
                    [*item.evidence, step.id],
                    "invalidated_by_later_step",
                    f"Apply the check on {col} after {step.id}.",
                )
        if (
            isinstance(step, HandleMissingStep)
            and step.params.strategy != "drop_row"
            and c.kind != "not_null"
        ):
            return _item(
                c,
                "partially_satisfied",
                f"{col} is checked by {', '.join(item.evidence)}, but the later step {step.id} "
                f"fills missing values ({step.params.strategy}) that were never checked.",
                [*item.evidence, step.id],
                "invalidated_by_later_step",
                f"Apply the check on {col} after {step.id}.",
            )
    return None


def _cast(c: Constraint, plan: Plan) -> CoverageItem:
    col, want = c.columns[0], c.params["type"]
    accepted = NUMERIC if want == "numeric" else {want}
    steps = plan.touching(col, CastTypesStep)
    for ctx in steps:
        got = ctx.step.params.casts[plan.alias(col, ctx.index)]
        if got in accepted:
            want_err = c.params.get("on_error")
            if want_err and ctx.step.params.on_error != want_err:
                return _item(
                    c,
                    "partially_satisfied",
                    f"{col} is cast to {got}, but failures are handled with "
                    f"{ctx.step.params.on_error} instead of {want_err}.",
                    [ctx.step.id],
                    "incorrect_failure_behaviour",
                    f"Cast {col} to {got} and reject rows that cannot be converted.",
                )
            return _item(c, "satisfied", f"{col} is cast to {got}.", [ctx.step.id])
    if steps:
        got = steps[-1].step.params.casts[plan.alias(col, steps[-1].index)]
        return _item(
            c,
            "violated",
            f"{col} must become {want}, but the plan casts it to {got}.",
            [s.step.id for s in steps],
            "incorrect_type",
            f"Cast {col} to {want} instead of {got}.",
        )
    source_type = dict(plan.analysis.input_columns).get(col)
    if source_type in accepted:
        return _item(c, "satisfied", f"{col} is already {source_type}; no cast is needed.")
    return _item(
        c,
        "violated",
        f"No step casts {col} to {want}.",
        [],
        "missing_transformation",
        f"Cast {col} to {want}.",
    )


def _not_null(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    validating = plan.touching(col, ValidateNotNullStep)
    if validating and c.params.get("action") == "fail":
        # The requirement asked for the run to fail; rejecting and continuing is a different
        # outcome (the run succeeds with fewer rows), so it never satisfies the rule.
        fatal = [ctx for ctx in validating if ctx.step.params.on_failure == "fail_pipeline"]
        if fatal:
            return _item(
                c,
                "satisfied",
                f"A missing {col} fails the pipeline (fail_pipeline).",
                [ctx.step.id for ctx in fatal],
            )
        return _item(
            c,
            "violated",
            f"The requirement fails the pipeline when {col} is missing, but the plan only "
            f"rejects those rows ({validating[0].step.params.on_failure}) and continues.",
            [ctx.step.id for ctx in validating],
            "incorrect_failure_behaviour",
            f"Set on_failure to fail_pipeline for the not-null check on {col}.",
        )
    if validating:
        return _item(
            c,
            "satisfied",
            f"Rows with a missing {col} are {_verb(validating[0].step)}.",
            [ctx.step.id for ctx in validating],
        )
    for ctx in plan.touching(col, HandleMissingStep):
        if ctx.step.params.strategy == "drop_row":
            if c.params.get("action") == "reject":
                return _item(
                    c,
                    "partially_satisfied",
                    f"Rows with a missing {col} are silently removed (drop_row, counted as "
                    "filtering) instead of rejected and reported.",
                    [ctx.step.id],
                    "filter_instead_of_validation",
                    f"Reject rows where {col} is missing (validate_not_null).",
                )
            return _item(
                c,
                "satisfied",
                f"Rows with a missing {col} are removed (drop_row; "
                "counted as filtering, not rejection).",
                [ctx.step.id],
            )
        return _item(
            c,
            "partially_satisfied",
            f"Missing {col} values are filled "
            f"({ctx.step.params.strategy}) instead of being rejected.",
            [ctx.step.id],
            "different_null_handling",
            f"Reject rows with a missing {col}.",
        )
    return _item(
        c,
        "violated",
        f"Nothing rejects rows with a missing {col}.",
        [],
        "missing_transformation",
        f"Reject rows where {col} is missing.",
    )


def _verb(step: Any) -> str:
    return (
        "rejected"
        if getattr(step.params, "on_failure", "reject_row") == "reject_row"
        else "fatal (fail_pipeline)"
    )


def _bound_cmp(want: Any, got: Any, upper: bool) -> int:
    """-1 looser, 0 equal, 1 stricter (None = no bound)."""
    if want is None:
        return 0 if got is None else 1
    if got is None:
        return -1
    w, g = Decimal(str(want)), Decimal(str(got))
    if w == g:
        return 0
    return (1 if g < w else -1) if upper else (1 if g > w else -1)


def _range(c: Constraint, plan: Plan) -> CoverageItem:
    col, p = c.columns[0], c.params
    want = (
        f"{col} {'≥' if p.get('inclusive', True) else '>'} {p['min']}"
        if p.get("min") is not None
        else ""
    )
    if p.get("max") is not None:
        want += (" and " if want else f"{col} ") + f"≤ {p['max']}"
    best: CoverageItem | None = None
    for ctx in plan.touching(col, ValidateRangeStep):
        sp = ctx.step.params
        lo = _bound_cmp(p.get("min"), sp.min, upper=False)
        hi = _bound_cmp(p.get("max"), sp.max, upper=True)
        if (
            p.get("min") is not None
            and sp.min is not None
            and Decimal(str(p["min"])) == Decimal(str(sp.min))
            and sp.inclusive != p.get("inclusive", True)
        ):
            lo = 1 if not sp.inclusive else -1
        if lo < 0 or hi < 0:
            best = best or _item(
                c,
                "violated",
                f"Expected {want}; the plan's range on {col} is looser "
                f"(min {sp.min}, max {sp.max}).",
                [ctx.step.id],
                "missing_boundary",
                f"Validate {want}.",
            )
            continue
        if lo == 0 and hi == 0:
            pre = _preempting_filter(plan, col, ctx.index, p)
            if pre is not None and p.get("mode") != "filter":
                return _item(
                    c,
                    "partially_satisfied",
                    f"{want} is validated by {ctx.step.id}, but the earlier filter {pre} already "
                    "removes those rows silently (and may remove valid ones), so nothing is "
                    "rejected or reported.",
                    [ctx.step.id, pre],
                    "validation_preempted_by_filter",
                    f"Remove the filter {pre} and keep the validation of {want}.",
                )
            if p.get("mode") == "filter":
                return _item(
                    c,
                    "partially_satisfied",
                    f"{want} is enforced by validation (rows are "
                    "rejected) where a filter (rows silently removed) was requested.",
                    [ctx.step.id],
                    "validation_instead_of_filter",
                )
            return _item(c, "satisfied", f"{want} is validated.", [ctx.step.id])
        best = _item(
            c,
            "partially_satisfied",
            f"The plan's range on {col} (min {sp.min}, max "
            f"{sp.max}) is stricter than requested ({want}).",
            [ctx.step.id],
            "stricter_than_requested",
        )
    for ctx in plan.touching(col, FilterRowsStep):
        conds = [x for x in ctx.step.params.conditions if x.column == plan.alias(col, ctx.index)]
        lo_ok = p.get("min") is None or any(
            x.operator == ("gte" if p.get("inclusive", True) else "gt")
            and _norm(x.value) == _norm(p["min"])
            for x in conds
        )
        hi_ok = p.get("max") is None or any(
            x.operator == "lte" and _norm(x.value) == _norm(p["max"]) for x in conds
        )
        if lo_ok and hi_ok and ctx.step.params.combine == "and":
            if p.get("mode") == "validate":
                return _item(
                    c,
                    "partially_satisfied",
                    f"{want} is applied as a filter: violating rows "
                    "are silently removed instead of rejected and reported.",
                    [ctx.step.id],
                    "filter_instead_of_validation",
                    f"Validate {want} and reject violating rows.",
                )
            return _item(c, "satisfied", f"Rows outside {want} are filtered out.", [ctx.step.id])
    return best or _item(
        c,
        "violated",
        f"Nothing enforces {want}.",
        [],
        "missing_transformation",
        f"Validate {want}.",
    )


def _preempting_filter(plan: Plan, col: str, before: int, p: dict[str, Any]) -> str | None:
    """An earlier and-combined filter that already removes the values a range validation would
    reject (so the validation can never reject anything)."""
    for ctx in plan.analysis.steps[:before]:
        if not isinstance(ctx.step, FilterRowsStep) or ctx.step.params.combine != "and":
            continue
        for x in ctx.step.params.conditions:
            if (
                x.column != plan.alias(col, ctx.index)
                or x.value is None
                or isinstance(x.value, list)
            ):
                continue
            try:
                v = Decimal(str(x.value))
            except (InvalidOperation, ValueError):
                continue
            low, high = p.get("min"), p.get("max")
            if low is not None and x.operator in {"gt", "gte"} and v >= Decimal(str(low)):
                return str(ctx.step.id)
            if high is not None and x.operator in {"lt", "lte"} and v <= Decimal(str(high)):
                return str(ctx.step.id)
            if x.operator == "not_null":
                continue
    return None


def _allowed(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    want = {_norm(v) for v in c.params["values"]}
    for ctx in plan.touching(col, ValidateAllowedValuesStep):
        got = {_norm(v) for v in ctx.step.params.values}
        if got == want:
            return _item(
                c, "satisfied", f"{col} is limited to the requested values.", [ctx.step.id]
            )
        if got < want:
            return _item(
                c,
                "partially_satisfied",
                f"{col} allows fewer values than requested.",
                [ctx.step.id],
                "stricter_than_requested",
            )
        return _item(
            c,
            "violated",
            f"{col} allows values that were not requested: {', '.join(sorted(got - want))[:200]}.",
            [ctx.step.id],
            "looser_than_requested",
        )
    for ctx in plan.touching(col, FilterRowsStep):
        for x in ctx.step.params.conditions:
            if (
                x.operator == "in"
                and isinstance(x.value, list)
                and {_norm(v) for v in x.value} == want
            ):
                return _item(
                    c,
                    "partially_satisfied",
                    f"{col} values are filtered (silently removed) rather than validated.",
                    [ctx.step.id],
                    "filter_instead_of_validation",
                )
    return _item(
        c,
        "violated",
        f"Nothing restricts {col} to the requested values.",
        [],
        "missing_transformation",
        f"Validate that {col} is one of the requested values.",
    )


def _filter(c: Constraint, plan: Plan) -> CoverageItem:
    op, value = c.params["operator"], c.params["value"]
    conditions = [
        (ctx, x)
        for ctx in plan.analysis.steps
        if isinstance(ctx.step, FilterRowsStep)
        for x in ctx.step.params.conditions
    ]
    if not c.columns:  # value set with no column: any condition with exactly these values
        want = {_norm(v) for v in (value if isinstance(value, list) else [value])}
        for ctx, x in conditions:
            got = {_norm(v) for v in (x.value if isinstance(x.value, list) else [x.value])}
            if x.operator in {"in", "eq"} and got == want:
                return _item(
                    c,
                    "satisfied",
                    f"Rows are limited to {sorted(want)} via {x.column} "
                    "(column inferred from the plan).",
                    [ctx.step.id],
                )
        return _item(
            c,
            "violated",
            f"No filter keeps only {sorted(want)}.",
            [],
            "missing_filter",
            "Add a filter for the requested values.",
        )
    col = c.columns[0]
    mine = [(ctx, x) for ctx, x in conditions if x.column == plan.alias(col, ctx.index)]
    if any(ctx.step.params.combine == "or" for ctx, _ in mine):
        return _item(
            c,
            "ambiguous",
            f"The filter on {col} is combined with OR; the requested condition is not guaranteed.",
            [ctx.step.id for ctx, _ in mine],
            "or_combination",
        )
    want_v = sorted(_norm(v) for v in value) if isinstance(value, list) else _norm(value)
    for ctx, x in mine:
        got_v = sorted(_norm(v) for v in x.value) if isinstance(x.value, list) else _norm(x.value)
        if got_v != want_v:
            continue
        if x.operator == op:
            note = ""
            col_type = ctx.before.get(x.column)
            if (
                isinstance(value, str)
                and len(str(value)) == 10
                and col_type
                and col_type.type == "string"
            ):
                note = " (compared as text; ISO dates order correctly as text)"
            return _item(c, "satisfied", f"{col} {op} {value}{note}.", [ctx.step.id])
        return _item(
            c,
            "violated",
            f"{col} uses '{x.operator}' where '{op}' was requested"
            + (f" ({c.ambiguity})" if c.ambiguity else "")
            + ".",
            [ctx.step.id],
            "incorrect_operator",
            f"Filter {col} {op} {value}.",
        )
    if mine:
        return _item(
            c,
            "violated",
            f"The filter on {col} uses other values than requested ({op} {value}).",
            [ctx.step.id for ctx, _ in mine],
            "incorrect_filter_value",
            f"Filter {col} {op} {value}.",
        )
    code = "missing_filter_boundary" if conditions else "missing_filter"
    return _item(
        c,
        "violated",
        f"No filter on {col} ({op} {value}).",
        [],
        code,
        f"Add a filter: {col} {op} {value}.",
    )


def _unique(c: Constraint, plan: Plan) -> CoverageItem:
    for ctx in plan.analysis.steps:
        cols = {plan.alias(x, ctx.index) for x in c.columns}
        if isinstance(ctx.step, ValidateUniqueStep) and set(ctx.step.params.columns) <= cols:
            return _item(
                c, "satisfied", f"{', '.join(c.columns)} is validated as unique.", [ctx.step.id]
            )
        if (
            isinstance(ctx.step, RemoveDuplicatesStep)
            and ctx.step.params.subset
            and set(ctx.step.params.subset) <= cols
        ):
            return _item(
                c,
                "satisfied",
                f"Duplicates of {', '.join(c.columns)} are removed (deduplication, not rejection).",
                [ctx.step.id],
            )
    return _item(
        c,
        "violated",
        f"Nothing makes {', '.join(c.columns)} unique.",
        [],
        "missing_transformation",
        f"Validate that {', '.join(c.columns)} is unique.",
    )


def _dedupe(c: Constraint, plan: Plan) -> CoverageItem:
    for ctx in [x for x in plan.analysis.steps if isinstance(x.step, RemoveDuplicatesStep)]:
        subset = ctx.step.params.subset
        if c.params.get("exact"):
            if subset is None or set(subset) == set(ctx.before):
                return _item(c, "satisfied", "Exact duplicate rows are removed.", [ctx.step.id])
        elif subset and set(subset) == {plan.alias(x, ctx.index) for x in c.columns}:
            return _item(
                c, "satisfied", f"Duplicates by {', '.join(c.columns)} are removed.", [ctx.step.id]
            )
    return _item(
        c,
        "violated",
        "No step removes the requested duplicates.",
        [],
        "missing_transformation",
        "Remove duplicate rows" + (f" by {', '.join(c.columns)}." if c.columns else "."),
    )


def _trim(c: Constraint, plan: Plan) -> CoverageItem:
    missing = [x for x in c.columns if not plan.touching(x, TrimWhitespaceStep)]
    if not missing:
        return _item(
            c,
            "satisfied",
            f"{', '.join(c.columns)} trimmed.",
            [s.step.id for x in c.columns for s in plan.touching(x, TrimWhitespaceStep)],
        )
    return _item(
        c,
        "violated",
        f"{', '.join(missing)} not trimmed.",
        [],
        "missing_transformation",
        f"Trim whitespace in {', '.join(missing)}.",
    )


def _fill(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    for ctx in plan.touching(col, HandleMissingStep):
        sp = ctx.step.params
        if sp.strategy == c.params["strategy"] and (
            sp.strategy != "fill_constant" or _norm(sp.value) == _norm(c.params.get("value"))
        ):
            return _item(
                c, "satisfied", f"Missing {col} values are filled ({sp.strategy}).", [ctx.step.id]
            )
        return _item(
            c,
            "violated",
            f"Missing {col} values use {sp.strategy}"
            + (f" {sp.value}" if sp.value is not None else "")
            + " instead of the requested fill.",
            [ctx.step.id],
            "incorrect_parameter",
        )
    return _item(
        c,
        "violated",
        f"Missing {col} values are not filled.",
        [],
        "missing_transformation",
        f"Fill missing {col} values as requested.",
    )


def _rename(c: Constraint, plan: Plan) -> CoverageItem:
    col, to = c.columns[0], c.params["to"]
    for ctx in plan.touching(col, RenameColumnsStep):
        got = ctx.step.params.mapping[plan.alias(col, ctx.index)]
        if got == to:
            return _item(c, "satisfied", f"{col} is renamed to {to}.", [ctx.step.id])
        return _item(
            c,
            "violated",
            f"{col} is renamed to {got}, not {to}.",
            [ctx.step.id],
            "incorrect_parameter",
        )
    return _item(
        c,
        "violated",
        f"{col} is not renamed to {to}.",
        [],
        "missing_transformation",
        f"Rename {col} to {to}.",
    )


def _drop(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    if plan.alias(col) not in plan.output:
        return _item(c, "satisfied", f"{col} is not in the output.", ["output"])
    mentioned = any(col.lower() in a.lower() for a in plan.spec.assumptions)
    return _item(
        c,
        "violated",
        f"{col} is still in the output"
        + (" although an assumption says it is removed" if mentioned else "")
        + ".",
        ["output"],
        "missing_transformation",
        f"Remove the column {col}.",
    )


def _keep(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    if plan.alias(col) in plan.output:
        return _item(c, "satisfied", f"{col} is kept in the output.", ["output"])
    return _item(
        c,
        "violated",
        f"{col} was requested but is missing from the output.",
        ["output"],
        "unexpected_output_schema",
        f"Keep the column {col}.",
    )


def _prohibited(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    if plan.alias(col) in plan.output:
        return _item(
            c,
            "violated",
            f"{col} must not be in the output but is.",
            ["output"],
            "prohibited_column_present",
            f"Remove the column {col}.",
        )
    return _item(c, "satisfied", f"{col} is not in the output.", ["output"])


def _output(c: Constraint, plan: Plan) -> CoverageItem:
    want = {plan.alias(x) for x in c.columns}
    if plan.output == want:
        return _item(c, "satisfied", "The output has exactly the requested columns.", ["output"])
    extra, missing = sorted(plan.output - want), sorted(want - plan.output)
    return _item(
        c,
        "violated",
        "Output columns differ: "
        + (f"unexpected {', '.join(extra)}" if extra else "")
        + ("; " if extra and missing else "")
        + (f"missing {', '.join(missing)}" if missing else "")
        + ".",
        ["output"],
        "unexpected_output_schema",
        f"Keep only {', '.join(c.columns)}.",
    )


def _failure(c: Constraint, plan: Plan) -> CoverageItem:
    mode, pct = c.params["mode"], c.params.get("percent")
    if c.params.get("no_fail"):
        return _no_fail(c, plan)
    wanted = QualityPolicy(failure_policy=mode, rejection_threshold_percent=pct)
    got = plan.spec.quality
    if quality_policy.at_least_as_strict(got, wanted):
        return _item(
            c,
            "satisfied",
            f"Failure policy {quality_policy.describe(got)} meets "
            f"{quality_policy.describe(wanted)}.",
            ["quality"],
        )
    return _item(
        c,
        "violated",
        f"Failure policy {quality_policy.describe(got)} is more permissive "
        f"than {quality_policy.describe(wanted)}.",
        ["quality"],
        "incorrect_failure_policy",
        None,
    )


def _no_fail(c: Constraint, plan: Plan) -> CoverageItem:
    """Invalid records are rejected and the pipeline continues: no pipeline-level threshold may
    fail the run and no step may fail it on a bad row."""
    policy = quality_policy.effective(plan.spec.quality)
    if policy.mode not in {"reject_and_continue", "reject_and_warn"}:
        return _item(
            c,
            "violated",
            f"Invalid records must not fail the pipeline, but the failure policy is "
            f"{quality_policy.describe(plan.spec.quality)}.",
            ["quality"],
            "incorrect_failure_policy",
            "Use the reject-and-continue failure policy.",
        )
    fatal = [
        ctx.step.id
        for ctx in plan.analysis.steps
        if getattr(ctx.step.params, "on_failure", None) == "fail_pipeline"
        or getattr(ctx.step.params, "on_error", None) == "fail_pipeline"
    ]
    if fatal:
        return _item(
            c,
            "violated",
            f"Invalid records must be rejected, but {', '.join(fatal)} fails the pipeline instead.",
            fatal,
            "incorrect_failure_behaviour",
            f"Reject invalid rows in {', '.join(fatal)} instead of failing the pipeline.",
        )
    return _item(
        c,
        "satisfied",
        f"Invalid records are rejected and the run continues "
        f"({quality_policy.describe(plan.spec.quality)}).",
        ["quality"],
    )


_LOSSY = {
    ("float", "decimal"),
    ("float", "integer"),
    ("decimal", "integer"),
    ("decimal", "float"),
    ("float", "boolean"),
    ("decimal", "boolean"),
    ("integer", "boolean"),
}


def value_changes(plan: Plan, col: str) -> list[tuple[str, str, str]]:
    """Steps that alter the stored values of an input column: (step id, op, reason)."""
    found: list[tuple[str, str, str]] = []
    for ctx in plan.touching(col, CastTypesStep, HandleMissingStep):
        name = plan.alias(col, ctx.index)
        step = ctx.step
        if isinstance(step, CastTypesStep):
            before = ctx.before.get(name)
            frm, to = (before.type if before else "unknown"), step.params.casts[name]
            if frm == to:
                continue
            reasons = [
                f"converts {col} from {frm} to {to}"
                + (" (lossy: precision or values can change)" if (frm, to) in _LOSSY else "")
            ]
            if step.params.on_error == "set_null":
                reasons.append("replaces values that cannot be converted with null")
            found.append((step.id, step.op, " and ".join(reasons)))
        elif step.params.strategy != "drop_row":
            found.append((step.id, step.op, f"fills missing {col} values ({step.params.strategy})"))
    return found


def _preserve_values(c: Constraint, plan: Plan) -> CoverageItem:
    col = c.columns[0]
    if c.params.get("scope") == "remaining" and plan.alias(col) not in plan.output:
        # "Preserve all other values" covers this column: removing it loses its values.
        return _item(
            c,
            "violated",
            f"{col} values must be preserved (all other values), but {col} is not in the "
            "output and no requirement asks to remove it.",
            [],
            "unauthorized_value_change",
            f"Keep {col}, or request its removal explicitly.",
        )
    changes = value_changes(plan, col)
    unauthorized = [x for x in changes if (x[1], col) not in plan.authorized]
    if unauthorized:
        return _item(
            c,
            "violated",
            f"{col} values must be preserved, but "
            + "; ".join(f"{sid} {why}" for sid, _, why in unauthorized)
            + ". No requirement, decision or policy authorizes this change.",
            [x[0] for x in unauthorized],
            "unauthorized_value_change",
            f"Remove the change to {col}, or request it explicitly.",
        )
    if changes:
        return _item(
            c,
            "partially_satisfied",
            f"{col} values must be preserved, but you explicitly asked for "
            + "; ".join(f"{sid} {why}" for sid, _, why in changes)
            + ". A reviewer must confirm the change is permitted.",
            [x[0] for x in changes],
            "preservation_conflict",
        )
    inferred = " (column chosen by its name)" if c.ambiguity else ""
    return _item(c, "satisfied", f"No step changes {col} values{inferred}.")


_ROW_REMOVING = (
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
    ValidateAllowedValuesStep,
    FilterRowsStep,
    RemoveDuplicatesStep,
    HandleMissingStep,
    CastTypesStep,
)


def row_removals(plan: Plan) -> list[tuple[str, list[str]]]:
    """Steps that can remove or reject rows, with the input columns they act on ([] = whole
    row)."""
    inputs = [n for n, _ in plan.analysis.input_columns]
    found: list[tuple[str, list[str]]] = []
    for ctx in plan.analysis.steps:
        step = ctx.step
        if not isinstance(step, _ROW_REMOVING):
            continue
        if isinstance(step, HandleMissingStep) and step.params.strategy != "drop_row":
            continue
        if isinstance(step, CastTypesStep) and step.params.on_error != "reject_row":
            continue
        if getattr(step.params, "on_failure", "reject_row") != "reject_row":
            continue
        cols = _step_columns(step)
        found.append((step.id, [n for n in inputs if plan.alias(n, ctx.index) in cols]))
    return found


def _comparable(ctx: StepContext) -> dict[str, Any]:
    """A step's parameters for comparison across versions. Column lists are order-free, and a
    deduplication subset naming every column available at that point equals ``subset: null``."""
    params = ctx.step.params.model_dump(mode="json")
    subset = params.get("subset")
    if isinstance(ctx.step, RemoveDuplicatesStep) and subset is not None:
        params["subset"] = None if set(subset) == set(ctx.before) else subset
    for key in ("columns", "subset"):
        if isinstance(ctx.step, SelectColumnsStep) and key == "columns":
            continue  # selection order is the output column order
        if isinstance(params.get(key), list):
            params[key] = sorted(params[key])
    return {"op": ctx.step.op, "params": params}


def _preserve_steps(c: Constraint, plan: Plan) -> CoverageItem:
    if plan.previous is None:
        return _item(
            c,
            "not_verifiable",
            "This instruction refers to steps of an earlier version, but no earlier valid "
            "version is available to compare with; a reviewer must confirm it.",
            code="not_parsed",
        )
    wanted = set(c.params.get("ops") or [])
    excepted = set(c.params.get("except") or [])

    def pick(steps: list[StepContext]) -> list[StepContext]:
        return [
            x for x in steps if ("*" in wanted and x.step.op not in excepted) or x.step.op in wanted
        ]

    before, now = pick(plan.previous.steps), pick(plan.analysis.steps)
    if not before and "*" in wanted:
        before_ops = {x.step.op for x in plan.previous.steps} - excepted
        if not now:
            return _item(
                c,
                "satisfied",
                "No other operation was added, removed or changed"
                + (f" (unchanged: {', '.join(sorted(before_ops))})." if before_ops else "."),
                [],
            )
    elif not before:
        return _item(
            c,
            "violated",
            "The earlier version has no " + ", ".join(sorted(wanted)) + " step to preserve.",
            [],
            "missing_transformation",
        )
    old = [_comparable(x) for x in before]
    new = [_comparable(x) for x in now]
    if old == new:
        return _item(
            c,
            "satisfied",
            "Unchanged from the earlier version (parameters, columns, failure behaviour and "
            "order): " + ", ".join(x.step.id for x in now) + ".",
            [x.step.id for x in now],
        )
    changes: list[str] = []
    for i in range(max(len(old), len(new))):
        o = old[i] if i < len(old) else None
        n = new[i] if i < len(new) else None
        if o == n:
            continue
        if o is None and n is not None:
            changes.append(f"{now[i].step.id} ({n['op']}) was added")
        elif n is None and o is not None:
            changes.append(f"{before[i].step.id} ({o['op']}) was removed")
        elif o is not None and n is not None and o["op"] != n["op"]:
            changes.append(f"the order changed at {now[i].step.id}")
        elif o is not None and n is not None:
            keys = set(o["params"]) | set(n["params"])
            diff = sorted(k for k in keys if o["params"].get(k) != n["params"].get(k))
            changes.append(f"{now[i].step.id} changed {', '.join(diff)}")
    return _item(
        c,
        "violated",
        "The steps you asked to preserve changed: " + "; ".join(changes) + ".",
        [x.step.id for x in now],
        "preserved_step_changed",
        "Restore the earlier version's steps exactly.",
    )


def _step_order(c: Constraint, plan: Plan) -> CoverageItem:
    op, after = str(c.params["op"]), c.params.get("relation") == "after"
    others = set(c.params.get("others") or [])
    mine = [x for x in plan.analysis.steps if x.step.op == op]
    theirs = [x for x in plan.analysis.steps if x.step.op in others]
    if not mine or not theirs:
        missing = op if not mine else ", ".join(sorted(others))
        return _item(
            c, "violated", f"The plan has no {missing} step to order.", [], "missing_transformation"
        )
    ok = (
        min(x.index for x in mine) > max(x.index for x in theirs)
        if after
        else max(x.index for x in mine) < min(x.index for x in theirs)
    )
    ids = [x.step.id for x in mine + theirs]
    where = "after" if after else "before"
    if ok:
        return _item(c, "satisfied", f"{op} runs {where} {', '.join(sorted(others))}.", ids)
    return _item(
        c,
        "violated",
        f"{op} must run {where} {', '.join(sorted(others))}, but the plan orders them otherwise.",
        ids,
        "incorrect_order",
        f"Move the {op} step {where} {', '.join(sorted(others))}.",
    )


def _preserve_rows(c: Constraint, plan: Plan) -> CoverageItem:
    scope = c.params.get("scope", "all")
    unbacked: list[str] = []
    backed: list[str] = []
    for sid, cols in row_removals(plan):
        traced = plan.traced.get(sid, set())
        loose = [] if "*" in traced else [x for x in cols if x not in traced]
        if "*" not in traced and (loose or not cols):
            unbacked.append(f"{sid} ({', '.join(loose) if loose else 'whole rows'})")
        else:
            backed.append(sid)
    if unbacked:
        return _item(
            c,
            "violated",
            "Valid records must be preserved, but "
            + "; ".join(unbacked)
            + " can remove or reject rows without a requirement, decision or policy asking for it.",
            [u.split(" ")[0] for u in unbacked],
            "unauthorized_row_rejection",
            "Remove the unrequested row checks, or request them explicitly.",
        )
    if scope == "all" and backed:
        return _item(
            c,
            "partially_satisfied",
            "All records must be preserved, but "
            + ", ".join(backed)
            + " reject rows as other rules require. A reviewer must decide which applies.",
            backed,
            "preservation_conflict",
        )
    return _item(
        c,
        "satisfied",
        "Only rows that fail a requested or policy-backed rule can be removed."
        if backed
        else "No step removes rows.",
        backed,
    )


def _decision_op(c: Constraint, plan: Plan) -> CoverageItem:
    op, col = c.params["op"], c.columns[0] if c.columns else ""
    present = [
        ctx.step.id
        for ctx in plan.analysis.steps
        if ctx.step.op == op and (not col or plan.alias(col, ctx.index) in _step_columns(ctx.step))
    ]
    if c.kind == "rejected_operation":
        if present:
            return _item(
                c,
                "violated",
                f"You rejected '{op}' on {col}, but the plan contains it.",
                present,
                "rejected_decision_applied",
                f"Remove the {op} step on {col}.",
            )
        return _item(c, "satisfied", f"The rejected '{op}' on {col} is absent.")
    if present:
        return _item(c, "satisfied", f"The accepted '{op}' is in the plan.", present)
    return _item(c, "violated", f"The accepted '{op}' is missing.", [], "decision_not_represented")


_ON_ERROR = {
    "reject_row": "reject the record",
    "set_null": "set the value to null",
    "fail_pipeline": "fail the run",
}


def _cast_on_error(c: Constraint, plan: Plan) -> CoverageItem:
    """The conversion of the column must treat values it cannot convert as stated. Only the
    cast step's own ``on_error`` counts: the pipeline-level failure policy decides whether a run
    with rejections succeeds, never whether an invalid value is rejected."""
    col, want = c.columns[0], c.params["on_error"]
    steps = plan.touching(col, CastTypesStep)
    if not steps:
        return _item(
            c,
            "not_verifiable",
            f"No step converts {col}, so the plan never decides which of its values are invalid; "
            "a reviewer must confirm how invalid values are handled.",
            [],
            "invalid_values_undefined",
            f"Cast {col} with on_error={want}.",
        )
    wrong = [ctx for ctx in steps if ctx.step.params.on_error != want]
    if wrong:
        got = wrong[0].step.params.on_error
        return _item(
            c,
            "violated",
            f"Invalid {col} values must {_ON_ERROR[want]}, but {wrong[0].step.id} handles them "
            f"with {got} ({_ON_ERROR[got]}).",
            [ctx.step.id for ctx in wrong],
            "incorrect_failure_behaviour",
            f"Set on_error={want} on the cast of {col}.",
        )
    return _item(
        c,
        "satisfied",
        f"Invalid {col} values {_ON_ERROR[want].replace('the record', 'their record')} "
        f"(on_error={want}).",
        [ctx.step.id for ctx in steps],
    )


_OP_LABELS = {
    "handle_missing": "imputation",
    "filter_rows": "filtering",
    "remove_duplicates": "deduplication",
    "trim_whitespace": "trimming",
    "rename_columns": "renaming",
}


def _explained(ctx: StepContext, plan: Plan) -> bool:
    """Whether a step is backed by a requirement, decision or policy rule (``plan.traced`` /
    ``plan.authorized``, set by the engine before this check), or provably changes nothing."""
    step = ctx.step
    inputs = [n for n, _ in plan.analysis.input_columns]
    if isinstance(step, SelectColumnsStep):
        if list(ctx.before) == list(ctx.after):
            return True  # keeps every column in order: no data change (redundancy is reported)
        if ("select_columns", "*") in plan.authorized:
            return True
        dropped = set(ctx.before) - set(ctx.after)
        sources = {n for n in inputs if plan.alias(n, ctx.index) in dropped}
        return len(sources) == len(dropped) and all(
            ("select_columns", n) in plan.authorized for n in sources
        )
    traced = plan.traced.get(step.id)
    if traced is None:
        return False
    if "*" in traced:
        return True
    cols = _step_columns(step)
    acted = {n for n in inputs if plan.alias(n, ctx.index) in cols}
    return bool(acted) and acted <= traced


def _prohibited_operation(c: Constraint, plan: Plan) -> CoverageItem:
    ops = list(c.params.get("ops") or [])
    others = bool(c.params.get("others"))
    present: list[str] = []
    conflicting: list[str] = []
    unexplained: list[str] = []
    for ctx in plan.analysis.steps:
        step = ctx.step
        if step.op in ops:
            (conflicting if _explained(ctx, plan) else present).append(f"{step.id} ({step.op})")
        elif others and not _explained(ctx, plan):
            unexplained.append(f"{step.id} ({step.op})")
    labels = [_OP_LABELS.get(o, o) for o in ops]
    named = " or ".join([", ".join(labels[:-1]), labels[-1]] if len(labels) > 1 else labels)
    scope = " and ".join(x for x in (named, "unrequested transformations" if others else "") if x)
    if present or unexplained:
        found = present + unexplained
        return _item(
            c,
            "violated",
            f"The requirement prohibits {scope}, but the plan contains " + "; ".join(found) + ".",
            [f.split(" ")[0] for f in found],
            "prohibited_operation_present",
            "Remove the prohibited or unrequested steps.",
        )
    if conflicting:
        return _item(
            c,
            "ambiguous",
            f"The requirement prohibits {scope}, but another rule asks for "
            + "; ".join(conflicting)
            + ". A reviewer must decide which applies.",
            [f.split(" ")[0] for f in conflicting],
            "conflicting_requirements",
        )
    parts = [f"no {named} step" if named else "", "every step is backed by a requirement, "
             "decision or policy" if others else ""]  # fmt: skip
    text = "; ".join(p for p in parts if p)
    return _item(c, "satisfied", text[0].upper() + text[1:] + ".")


def _output_name(c: Constraint, plan: Plan) -> CoverageItem:
    want = str(c.params["name"])
    output = plan.spec.output
    got = getattr(output, "dataset_name", None) or getattr(output, "table", None)
    if not got:
        return _item(
            c,
            "not_verifiable",
            f"The output must be named {want}, but this destination type has no name to check.",
            ["output"],
        )
    norm = want.lower().removesuffix(".csv")
    if str(got).lower().removesuffix(".csv") == norm:
        return _item(c, "satisfied", f"The output is saved as {got}.", ["output"])
    return _item(
        c,
        "violated",
        f"The output must be saved as {want}, but the plan saves it as {got}.",
        ["output"],
        "incorrect_output_name",
        f"Name the output {want}.",
    )


_HANDLERS = {
    "cast": _cast,
    "not_null": _not_null,
    "range": _range,
    "allowed_values": _allowed,
    "filter": _filter,
    "unique": _unique,
    "dedupe": _dedupe,
    "trim": _trim,
    "fill_missing": _fill,
    "rename": _rename,
    "drop_column": _drop,
    "keep_column": _keep,
    "prohibited_column": _prohibited,
    "output_columns": _output,
    "failure_policy": _failure,
    "rejected_operation": _decision_op,
    "accepted_operation": _decision_op,
    "preserve_values": _preserve_values,
    "preserve_steps": _preserve_steps,
    "step_order": _step_order,
    "preserve_rows": _preserve_rows,
    "cast_on_error": _cast_on_error,
    "prohibited_operation": _prohibited_operation,
    "output_name": _output_name,
}
