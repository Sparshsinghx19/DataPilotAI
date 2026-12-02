"""YAML target: a declarative, portable pipeline definition (``pipeline.yaml``).

The document is produced with ``yaml.safe_dump`` from plain data (the dumper quotes every string
that needs it), lists the steps in spec order with the column schema after each step, and the
runtime bindings. It is the hand-off format for the M6 worker or another orchestrator.
"""

from __future__ import annotations

from typing import Any

import yaml  # type: ignore[import-untyped]  # PyYAML ships no stubs; output is plain data

from app.compiler.analysis import Analysis
from app.compiler.render import Provenance
from app.pipelines.quality import effective
from app.pipelines.spec import PipelineSpec

_BP_RULE = "rows_rejected * 10000 > rows_read * threshold_basis_points"
_EXCEEDED = {
    "legacy_max_ratio": "rows_read > 0 and rows_rejected / rows_read > max_ratio",
    "reject_and_warn": _BP_RULE + " (warning)",
    "reject_and_fail_above_threshold": _BP_RULE + " (failure)",
    "strict": "rows_rejected > 0 (failure)",
}


def _schema(columns: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": n, "type": s.type, "nullable": s.nullable} for n, s in columns.items()]


def generate(spec: PipelineSpec, analysis: Analysis, prov: Provenance) -> dict[str, str]:
    doc = spec.model_dump(mode="json", by_alias=True)
    document: dict[str, Any] = {
        "apiVersion": "datapilot.io/pipeline/v1",
        "kind": "Pipeline",
        "metadata": {
            "name": spec.metadata.name,
            "pipeline_id": prov.pipeline_id,
            "version": prov.version,
            "spec_sha256": prov.spec_hash,
            "compiler_version": prov.compiler_version,
            "review_required": prov.requires_review,
        },
        "bindings": {
            "input": {"format": "csv", "required": True, "env": "DATAPILOT_INPUT"},
            "output": {"env": "DATAPILOT_OUTPUT", "destination": doc["output"]},
            "rejected": {
                "env": "DATAPILOT_REJECTED",
                "enabled": spec.quality.rejected_rows_output,
            },
        },
        "source": {**doc["source"], "schema": doc["schema"]["columns"]},
        "steps": [
            {
                "id": ctx.step.id,
                "op": ctx.step.op,
                "params": doc["steps"][ctx.index]["params"],
                "schema_after": _schema(ctx.after),
            }
            for ctx in analysis.steps
        ],
        "output_schema": _schema(analysis.output_columns),
        "quality": doc["quality"],
        "failure_policy": {
            **effective(spec.quality).runtime_literal(),
            "exceeded_when": _EXCEEDED.get(effective(spec.quality).mode, "never (no threshold)"),
            "evaluated": "after all steps, before any output is written",
        },
        "execution": doc["execution"],
        "policy_references": [
            {
                "source_id": r["source_id"],
                "requirement": r["requirement"],
                "applied_in_steps": r["applied_in_steps"],
            }
            for r in doc["policy_references"]
        ],
    }
    body = yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100)
    return {"pipeline.yaml": prov.yaml_header("yaml") + body}
