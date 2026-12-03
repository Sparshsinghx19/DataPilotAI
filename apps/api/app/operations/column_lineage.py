"""Deterministic column-level lineage of a pipeline specification (docs/operations.md §Lineage).

Derived from the allowlisted operations only; no inference. The current operation set has no
derived (computed) columns, so every output column comes from exactly one input column. Row-level
operations (filters, deduplication, validations, ``drop_row`` handling) are reported as row
effects with the columns they read; they do not change column identity. An operation this module
does not recognize makes the result ``complete: False`` rather than guessing.
"""

from __future__ import annotations

from typing import Any

from app.pipelines.spec import (
    CastTypesStep,
    FilterRowsStep,
    HandleMissingStep,
    PipelineSpec,
    RemoveDuplicatesStep,
    RenameColumnsStep,
    SelectColumnsStep,
    TrimWhitespaceStep,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
)

_VALIDATIONS = (
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
    ValidateAllowedValuesStep,
)


def column_lineage(spec: PipelineSpec) -> dict[str, Any]:
    columns: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for col in spec.schema_.columns:
        columns[col.name] = {
            "source": col.name,
            "source_type": col.type,
            "type": col.type,
            "transformations": [],
        }
        order.append(col.name)
    removed: list[dict[str, Any]] = []
    row_effects: list[dict[str, Any]] = []
    unknown: list[str] = []

    def note(name: str, step_id: str, op: str, effect: str) -> None:
        if name in columns:
            columns[name]["transformations"].append(
                {"step_id": step_id, "op": op, "effect": effect}
            )

    for step in spec.steps:
        if isinstance(step, SelectColumnsStep):
            keep = list(step.params.columns)
            for name in order:
                if name not in keep:
                    removed.append(
                        {"column": name, "source": columns[name]["source"], "step_id": step.id}
                    )
            order = [c for c in keep if c in columns]
            columns = {c: columns[c] for c in order}
        elif isinstance(step, RenameColumnsStep):
            mapping = step.params.mapping
            renamed: dict[str, dict[str, Any]] = {}
            new_order = []
            for name in order:
                target = mapping.get(name, name)
                entry = columns[name]
                if target != name:
                    entry["transformations"].append(
                        {"step_id": step.id, "op": step.op, "effect": f"renamed from {name!r}"}
                    )
                renamed[target] = entry
                new_order.append(target)
            columns, order = renamed, new_order
        elif isinstance(step, CastTypesStep):
            for name, target in step.params.casts.items():
                if name in columns:
                    note(
                        name,
                        step.id,
                        step.op,
                        f"type {columns[name]['type']} → {target} "
                        f"(on error: {step.params.on_error})",
                    )
                    columns[name]["type"] = target
        elif isinstance(step, TrimWhitespaceStep):
            for name in step.params.columns:
                note(name, step.id, step.op, "surrounding whitespace removed")
        elif isinstance(step, HandleMissingStep):
            if step.params.strategy == "drop_row":
                row_effects.append(
                    {
                        "step_id": step.id,
                        "op": step.op,
                        "effect": "rows with missing values removed",
                        "columns": list(step.params.columns),
                    }
                )
            else:
                for name in step.params.columns:
                    note(
                        name,
                        step.id,
                        step.op,
                        f"missing values filled ({step.params.strategy.replace('_', ' ')})",
                    )
        elif isinstance(step, FilterRowsStep):
            row_effects.append(
                {
                    "step_id": step.id,
                    "op": step.op,
                    "effect": "rows filtered (intentional, not rejected)",
                    "columns": sorted({c.column for c in step.params.conditions}),
                }
            )
        elif isinstance(step, RemoveDuplicatesStep):
            row_effects.append(
                {
                    "step_id": step.id,
                    "op": step.op,
                    "effect": "duplicate rows removed (intentional, not rejected)",
                    "columns": list(step.params.subset or order),
                }
            )
        elif isinstance(step, _VALIDATIONS):
            params = step.params
            cols = list(getattr(params, "columns", None) or [getattr(params, "column", "")])
            row_effects.append(
                {
                    "step_id": step.id,
                    "op": step.op,
                    "effect": f"rows failing the check: {params.on_failure.replace('_', ' ')}",
                    "columns": [c for c in cols if c],
                }
            )
        else:  # pragma: no cover - every allowlisted op is handled above
            unknown.append(getattr(step, "op", "?"))
    return {
        "complete": not unknown,
        "unsupported_ops": unknown,
        "outputs": [{"column": name, **columns[name]} for name in order],
        "removed": removed,
        "row_effects": row_effects,
    }
