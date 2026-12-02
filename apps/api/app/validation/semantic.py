"""Semantic analysis of a PipelineSpec beyond structural validity (M5).

``blocking`` findings are proven from the spec alone (no row can pass a filter, a validation
rejects every row a filter keeps, a confirmed decision is violated, a policy-backed constraint
was weakened). ``warning`` / ``info`` findings are potential risks. Nothing is rewritten here.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal, InvalidOperation
from typing import Any

from app.compiler.analysis import Analysis
from app.pipelines.spec import (
    CastTypesStep,
    FilterRowsStep,
    HandleMissingStep,
    PipelineSpec,
    RemoveDuplicatesStep,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
)
from app.validation.models import Issue

_REJECTING = (ValidateNotNullStep, ValidateRangeStep, ValidateUniqueStep, ValidateAllowedValuesStep)


def _key(value: Any) -> Any:
    """A comparable key for literals of one column (numbers, ISO dates, text)."""
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, int | float):
        return (1, Decimal(str(value)))
    if isinstance(value, str):
        try:
            return (2, dt.date.fromisoformat(value[:10]).isoformat() + value[10:])
        except ValueError:
            pass
        try:
            return (1, Decimal(value))
        except InvalidOperation:
            return (3, value)
    return (4, str(value))


class _Bounds:
    """And-combined conditions on one column: a feasible interval / value set."""

    def __init__(self) -> None:
        self.low: tuple[Any, bool] | None = None  # (key, inclusive)
        self.high: tuple[Any, bool] | None = None
        self.allowed: set[Any] | None = None
        self.excluded: set[Any] = set()
        self.null_only = False
        self.not_null = False
        self.steps: list[str] = []

    def add(self, op: str, value: Any, step: str) -> None:
        self.steps.append(step)
        if op == "is_null":
            self.null_only = True
            return
        self.not_null = True
        if op == "not_null":
            return
        if op in {"in", "eq"}:
            values = {_key(v) for v in (value if isinstance(value, list) else [value])}
            self.allowed = values if self.allowed is None else self.allowed & values
        elif op in {"ne", "not_in"}:
            self.excluded |= {_key(v) for v in (value if isinstance(value, list) else [value])}
        elif op in {"gt", "gte"}:
            k = (_key(value), op == "gte")
            if self.low is None or k[0] > self.low[0] or (k[0] == self.low[0] and not k[1]):
                self.low = k
        elif op in {"lt", "lte"}:
            k = (_key(value), op == "lte")
            if self.high is None or k[0] < self.high[0] or (k[0] == self.high[0] and not k[1]):
                self.high = k

    def empty(self) -> str | None:
        if self.null_only and self.not_null:
            return "a condition requires null and another a value"
        if self.low and self.high:
            try:
                if self.low[0] > self.high[0] or (
                    self.low[0] == self.high[0] and not (self.low[1] and self.high[1])
                ):
                    return "the lower bound is above the upper bound"
            except TypeError:
                return None
        if self.allowed is not None:
            remaining = {
                v
                for v in self.allowed - self.excluded
                if (self.low is None or _cmp_ok(v, self.low, low=True))
                and (self.high is None or _cmp_ok(v, self.high, low=False))
            }
            if not remaining:
                return "no allowed value satisfies every condition"
        return None


def _cmp_ok(v: Any, bound: tuple[Any, bool], *, low: bool) -> bool:
    try:
        return bool(
            (v >= bound[0] if bound[1] else v > bound[0])
            if low
            else (v <= bound[0] if bound[1] else v < bound[0])
        )
    except TypeError:
        return True


def analyse(spec: PipelineSpec, analysis: Analysis) -> list[Issue]:
    issues: list[Issue] = []
    bounds: dict[str, _Bounds] = {}
    seen_steps: dict[str, str] = {}
    filled: dict[str, str] = {}
    dropped_missing: dict[str, str] = {}
    validated_null: dict[str, str] = {}
    dedup_subsets: list[tuple[set[str] | None, str]] = []
    for ctx in analysis.steps:
        step, p = ctx.step, ctx.step.params
        signature = json.dumps({"op": step.op, "params": p.model_dump(mode="json")}, sort_keys=True)
        if signature in seen_steps:
            issues.append(
                Issue(
                    layer="semantic",
                    severity="warning",
                    code="redundant_step",
                    path=f"steps.{step.id}",
                    message=f"Step {step.id} repeats {seen_steps[signature]} exactly.",
                )
            )
        seen_steps[signature] = step.id
        if isinstance(step, FilterRowsStep):
            if p.combine == "and":
                for c in p.conditions:
                    bounds.setdefault(c.column, _Bounds()).add(c.operator, c.value, step.id)
                for column, b in bounds.items():
                    reason = b.empty()
                    if reason and step.id in b.steps:
                        issues.append(
                            Issue(
                                layer="semantic",
                                severity="blocking",
                                code="filter_always_false",
                                path=f"steps.{step.id}",
                                message=f"No row can pass the filters on {column}: {reason}. The "
                                "output would always be empty.",
                                evidence={"steps": sorted(set(b.steps))},
                                suggestion=f"Correct the conditions on {column}.",
                            )
                        )
            for c in p.conditions:
                col = ctx.before.get(c.column)
                if (
                    col is not None
                    and col.type == "string"
                    and isinstance(c.value, str)
                    and len(c.value) == 10
                    and c.value[4] == "-"
                    and c.operator in {"gt", "gte", "lt", "lte"}
                ):
                    issues.append(
                        Issue(
                            layer="semantic",
                            severity="warning",
                            code="text_date_comparison",
                            path=f"steps.{step.id}",
                            message=f"{c.column} is still text when compared with {c.value}; "
                            "values that are not ISO dates compare incorrectly.",
                            suggestion=f"Cast {c.column} to date before filtering on it.",
                        )
                    )
        elif isinstance(step, ValidateRangeStep):
            rb = bounds.get(p.column)
            if rb is not None and rb.not_null:
                keep_low, keep_high = rb.low, rb.high
                try:
                    low_done = p.min is None or (
                        keep_low is not None and keep_low[0] >= _key(p.min)
                    )
                    high_done = p.max is None or (
                        keep_high is not None and keep_high[0] <= _key(p.max)
                    )
                except TypeError:
                    low_done = high_done = False
                if low_done and high_done:
                    issues.append(
                        Issue(
                            layer="semantic",
                            severity="warning",
                            code="ineffective_validation",
                            path=f"steps.{step.id}",
                            message=f"Earlier filters ({', '.join(sorted(set(rb.steps)))}) "
                            f"already remove every value {step.id} would reject, so it can "
                            "never reject or report a row.",
                            suggestion=f"Validate {p.column} instead of filtering it, or "
                            "remove the redundant validation.",
                        )
                    )
                if p.max is not None and keep_low is not None:
                    try:
                        if keep_low[0] > _key(p.max) or (
                            keep_low[0] == _key(p.max) and not keep_low[1]
                        ):
                            issues.append(
                                Issue(
                                    layer="semantic",
                                    severity="blocking",
                                    code="validation_rejects_everything",
                                    path=f"steps.{step.id}",
                                    message=f"Earlier filters keep only {p.column} above {p.max}; "
                                    f"{step.id} rejects every remaining row.",
                                )
                            )
                    except TypeError:
                        pass
                if p.min is not None and keep_high is not None:
                    try:
                        if keep_high[0] < _key(p.min) or (
                            keep_high[0] == _key(p.min) and not keep_high[1]
                        ):
                            issues.append(
                                Issue(
                                    layer="semantic",
                                    severity="blocking",
                                    code="validation_rejects_everything",
                                    path=f"steps.{step.id}",
                                    message=f"Earlier filters keep only {p.column} below {p.min}; "
                                    f"{step.id} rejects every remaining row.",
                                )
                            )
                    except TypeError:
                        pass
        elif isinstance(step, HandleMissingStep):
            for c in p.columns:
                if p.strategy == "drop_row":
                    dropped_missing[c] = step.id
                else:
                    filled[c] = step.id
                    if c in validated_null:
                        issues.append(
                            Issue(
                                layer="semantic",
                                severity="warning",
                                code="ineffective_step",
                                path=f"steps.{step.id}",
                                message=f"{c} cannot be missing after {validated_null[c]}; "
                                "the fill "
                                f"in {step.id} never applies.",
                            )
                        )
        elif isinstance(step, ValidateNotNullStep):
            for c in p.columns:
                if c in filled:
                    issues.append(
                        Issue(
                            layer="semantic",
                            severity="warning",
                            code="ineffective_validation",
                            path=f"steps.{step.id}",
                            message=f"{c} was already filled by {filled[c]}, so {step.id} "
                            "can never "
                            "reject a row for it.",
                            suggestion=f"Decide whether missing {c} values are filled or rejected.",
                        )
                    )
                elif c in dropped_missing:
                    issues.append(
                        Issue(
                            layer="semantic",
                            severity="info",
                            code="redundant_validation",
                            path=f"steps.{step.id}",
                            message=f"Rows with a missing {c} were already removed by "
                            f"{dropped_missing[c]}.",
                        )
                    )
                validated_null[c] = step.id
        elif isinstance(step, RemoveDuplicatesStep):
            dedup_subsets.append((set(p.subset) if p.subset else None, step.id))
        elif isinstance(step, ValidateUniqueStep):
            for subset, sid in dedup_subsets:
                if subset is not None and subset <= set(p.columns):
                    issues.append(
                        Issue(
                            layer="semantic",
                            severity="info",
                            code="redundant_validation",
                            path=f"steps.{step.id}",
                            message=f"{sid} already removed duplicates of "
                            f"{', '.join(sorted(subset))}; "
                            f"{step.id} can no longer find any.",
                        )
                    )
        elif isinstance(step, CastTypesStep) and p.on_error == "set_null":
            issues.append(
                Issue(
                    layer="semantic",
                    severity="warning",
                    code="silent_information_loss",
                    path=f"steps.{step.id}",
                    message=f"Values of {', '.join(p.casts)} that cannot be converted become null "
                    "without being reported.",
                )
            )
    rejecting = (
        any(
            isinstance(ctx.step, _REJECTING)
            and getattr(ctx.step.params, "on_failure", "") == "reject_row"
            for ctx in analysis.steps
        )
        or any(
            isinstance(ctx.step, CastTypesStep) and ctx.step.params.on_error == "reject_row"
            for ctx in analysis.steps
        )
        or any(t != "string" for _, t in analysis.input_columns)
    )
    mode = getattr(spec.quality, "failure_policy", "legacy_max_ratio")
    if not rejecting and mode in {"reject_and_warn", "reject_and_fail_above_threshold", "strict"}:
        issues.append(
            Issue(
                layer="semantic",
                severity="info",
                code="failure_policy_without_rejections",
                path="quality",
                message="No step can reject a row, so the pipeline failure policy can never "
                "trigger.",
            )
        )
    return issues
