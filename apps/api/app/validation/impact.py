"""Pre-execution impact assessment (M5). Every figure is labelled with its basis:
``verified`` (proven from the spec), ``profile_estimate`` (from M1 statistics of the profiled
dataset; not an execution result), ``configured`` (a configured limit) or ``unknown``."""

from __future__ import annotations

from typing import Any

from app.compiler.analysis import Analysis
from app.pipelines import quality as quality_policy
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


def assess(
    spec: PipelineSpec,
    analysis: Analysis,
    snapshot: dict[str, Any],
    planning: dict[str, Any],
    target_issues: dict[str, list[str]],
) -> dict[str, Any]:
    inputs = dict(analysis.input_columns)
    outputs = {n: s.type for n, s in analysis.output_columns.items()}
    renamed: dict[str, str] = {}
    for ctx in analysis.steps:
        if ctx.step.op == "rename_columns":
            renamed.update(ctx.step.params.mapping)
    removed = [c for c in inputs if c not in outputs and renamed.get(c) not in outputs]
    retyped = [
        {"column": c, "from": inputs[c], "to": outputs[renamed.get(c, c)]}
        for c in inputs
        if renamed.get(c, c) in outputs and outputs[renamed.get(c, c)] != inputs[c]
    ]
    rows = snapshot.get("row_count") if snapshot.get("kind", "dataset") == "dataset" else None
    stats = {c.get("name"): c for c in snapshot.get("columns", []) if isinstance(c, dict)}
    constraints, rejection, removal, loss = [], [], [], []
    for ctx in analysis.steps:
        step, p = ctx.step, ctx.step.params
        if isinstance(
            step,
            ValidateNotNullStep
            | ValidateRangeStep
            | ValidateUniqueStep
            | ValidateAllowedValuesStep,
        ):
            constraints.append(
                {
                    "step": step.id,
                    "op": step.op,
                    "on_failure": p.on_failure,
                    "columns": list(getattr(p, "columns", None) or [p.column]),
                }
            )
            entry: dict[str, Any] = {"step": step.id, "basis": "unknown", "estimate": None}
            if isinstance(step, ValidateNotNullStep) and rows:
                pcts = [stats.get(c, {}).get("null_pct") for c in p.columns]
                known = [x for x in pcts if isinstance(x, int | float)]
                if known and len(known) == len(pcts):
                    entry = {
                        "step": step.id,
                        "basis": "profile_estimate",
                        "estimate": f"at least {round(rows * max(known) / 100):,} of {rows:,} rows "
                        "have a missing value in the profiled dataset (upper bound for the "
                        "union not computed)",
                    }
            rejection.append(entry)
        elif isinstance(step, CastTypesStep):
            constraints.append(
                {"step": step.id, "op": step.op, "on_failure": p.on_error, "columns": list(p.casts)}
            )
            if p.on_error == "set_null":
                loss.append(
                    {
                        "step": step.id,
                        "detail": f"unconvertible values of {', '.join(p.casts)} become null",
                        "basis": "verified",
                    }
                )
            else:
                rejection.append(
                    {
                        "step": step.id,
                        "basis": "unknown",
                        "estimate": "rows whose value cannot be converted",
                    }
                )
        elif isinstance(step, FilterRowsStep | RemoveDuplicatesStep) or (
            isinstance(step, HandleMissingStep) and p.strategy == "drop_row"
        ):
            kind = "deduplication" if isinstance(step, RemoveDuplicatesStep) else "filtering"
            removal.append({"step": step.id, "kind": kind, "basis": "unknown"})
        elif isinstance(step, HandleMissingStep):
            loss.append(
                {
                    "step": step.id,
                    "detail": f"missing values of {', '.join(p.columns)} are "
                    f"replaced ({p.strategy}); the fact that they were missing is not kept",
                    "basis": "verified",
                }
            )
    for c in removed:
        loss.append(
            {"step": "output", "detail": f"column {c} is not in the output", "basis": "verified"}
        )
    intel = planning.get("intelligence") or {}
    unsupported = [
        {"title": r.get("title"), "reason": r.get("unsupported_reason")}
        for r in intel.get("recommendations", [])
        if not r.get("supported", True)
    ]
    return {
        "evidence": "records" if rows is not None else "schema_only",
        "evidence_note": None
        if rows is not None
        else (
            "Schema-only source: no record-level evidence exists; row effects are unknown until "
            "the pipeline runs on real input."
        ),
        "columns": {
            "input": len(inputs),
            "output": len(outputs),
            "removed": removed,
            "added": [c for c in outputs if c not in inputs and c not in renamed.values()],
            "renamed": renamed,
            "retyped": retyped,
        },
        "constraints": constraints,
        "potential_rejection": rejection,
        "intentional_removal": removal,
        "information_loss": loss,
        "failure_policy": quality_policy.summary(spec.quality, rows),
        "unsupported_recommendations": unsupported,
        "targets": {t: (problems or ["supported"]) for t, problems in target_issues.items()},
        "assumptions": list(spec.assumptions),
        "actual_results": (
            "not part of validation (synthetic data only); "
            "each approved execution records its actual results"
        ),
    }
