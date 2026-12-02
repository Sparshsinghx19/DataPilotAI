"""Data intelligence evaluation (Milestone 4.1). Deterministic: no model, no database.

Each synthetic dataset is profiled exactly like an M1 upload, analysed with the production
budget, and scored against the findings that are true (``expect``) or false (``forbid``) by
construction, plus objective-specific recommendation expectations. It also measures decision
coverage end to end through the real planner with a scripted model that ignores the accepted
decisions (the observed production failure), and reports latency and resource use.

    uv run python -m evals.data_intelligence                  # tuned + holdout
    uv run python -m evals.data_intelligence --suite holdout --out r.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.compiler.analysis import TARGETS, analyze
from app.intelligence.analysis import Budget, FullStats, analyze_records
from app.intelligence.models import IntelligenceReport
from app.intelligence.recommend import build_set
from app.pipelines.sources import fingerprint
from app.pipelines.validation import DatasetSnapshot
from app.services.dataset import _profile_dataframe_sync
from app.services.intelligence import load_sample
from app.services.pipelines import _TYPE_MAP
from evals.intelligence_datasets import HOLDOUT, TUNED, Synthetic

CLAIMS = {
    "derived_composite",
    "duplicate_column",
    "constant_column",
    "arithmetic_relationship",
    "functional_dependency",
    "semantic_type",
    "missing_values",
    "duplicate_rows",
    "whitespace_padding",
    "inconsistent_case",
    "out_of_range_percentage",
    "high_correlation",
    "outliers",
    "co_missing",
    "composite_name_unconfirmed",
}


def profile(ds: Synthetic, directory: Path) -> tuple[Path, DatasetSnapshot, FullStats]:
    """Write the CSV and profile it with the M1 upload code, as an upload would."""
    path = directory / f"{ds.name}.csv"
    path.write_text(ds.csv(), encoding="utf-8")
    rows, _, schema, quality, _, _ = _profile_dataframe_sync(path)
    columns = tuple(
        (c["name"], _TYPE_MAP.get(c["inferred_type"], "string"), bool(c["nullable"]))
        for c in schema["columns"]
    )
    snapshot = DatasetSnapshot(
        dataset_id=str(uuid4()),
        name=ds.name,
        columns=columns,
        row_count=rows,
        fingerprint=fingerprint(columns),
    )
    stats = FullStats(
        row_count=rows,
        duplicate_rows=quality["duplicate_row_count"],
        null_pct=quality["null_percentages"],
        distinct=quality["distinct_counts"],
    )
    return path, snapshot, stats


def analyse(
    ds: Synthetic, directory: Path, budget: Budget | None = None
) -> tuple[IntelligenceReport, DatasetSnapshot, float]:
    limits = budget or Budget()
    path, snapshot, stats = profile(ds, directory)
    started = time.perf_counter()
    sample = load_sample(
        path, snapshot.columns, snapshot.row_count, limits, started + limits.time_seconds
    )
    report = analyze_records(
        sample,
        stats,
        limits,
        source_name=ds.name,
        schema_fingerprint=snapshot.fingerprint,
        dataset_checksum=None,
    )
    return report, snapshot, round((time.perf_counter() - started) * 1000, 1)


def score(ds: Synthetic, report: IntelligenceReport) -> dict[str, Any]:
    ids = {f.id for f in report.findings}
    claims = {f.id for f in report.findings if f.kind in CLAIMS}
    tp = sorted(ds.expect & ids)
    fn = sorted(ds.expect - ids)
    fp = sorted(ds.forbid & ids)
    recs: dict[str, Any] = {}
    for objective in sorted(set(ds.rec_expect) | set(ds.rec_forbid)):
        target = (
            "Sales_Amount"
            if objective == "ml_features" and "Sales_Amount" in {c.name for c in report.columns}
            else None
        )
        rset = build_set(report, "", objective, target)  # type: ignore[arg-type]
        actionable = {
            r.id for r in rset.recommendations if r.kind == "transformation" and r.supported
        }
        want, avoid = ds.rec_expect.get(objective, set()), ds.rec_forbid.get(objective, set())
        recs[objective] = {
            "expected_found": sorted(want & actionable),
            "expected_missing": sorted(want - actionable),
            "forbidden_present": sorted(avoid & actionable),
            "transformations": len(actionable),
            "advisories": sum(1 for r in rset.recommendations if r.kind == "advisory"),
            "unsupported": sum(1 for r in rset.recommendations if not r.supported),
            "compiles": _compiles(rset, report),
        }
    return {
        "dataset": ds.name,
        "rows": report.rows_total,
        "findings": len(report.findings),
        "claims": len(claims),
        "true_positives": tp,
        "false_negatives": fn,
        "false_positives": fp,
        "complete": report.complete,
        "resources": report.resources,
        "recommendations": recs,
    }


def _compiles(rset: Any, report: IntelligenceReport) -> bool:
    """Every option of every supported recommendation compiles on all four targets."""
    from app.pipelines.spec import PipelineSpec

    columns = [{"name": c.name, "type": c.type, "nullable": True} for c in report.columns]
    for rec in rset.recommendations:
        for option in rec.options:
            steps = list(option.effect.steps)
            if option.effect.drop_columns:
                keep = [c["name"] for c in columns if c["name"] not in option.effect.drop_columns]
                steps.append({"id": "keep", "op": "select_columns", "params": {"columns": keep}})
            if not steps:
                continue
            spec = PipelineSpec.model_validate(
                {
                    "spec_version": "1.0",
                    "metadata": {
                        "name": "eval_plan",
                        "source_requirement": "eval",
                        "generated_by": "user",
                    },
                    "source": {
                        "type": "schema_only",
                        "schema_name": report.source_name,
                        "origin": "manual",
                    },
                    "schema": {"columns": columns},
                    "steps": steps,
                    "output": {"type": "managed_dataset", "dataset_name": "out"},
                }
            )
            for target in TARGETS:
                if analyze(spec, target).issues:
                    return False
    return True


async def coverage_case() -> dict[str, Any]:
    """The observed failure: the user accepts removing a derived column, the model 'acknowledges'
    it in assumptions but omits the step. The coverage check must still deliver it."""
    from app.intelligence.decisions import Directives
    from app.pipelines.planner import PipelinePlanner, PlannerConfig, PlannerInput
    from tests.knowledge.fakes import ScriptedLLM

    ds = TUNED[0]()
    with tempfile.TemporaryDirectory() as tmp:
        _, snapshot, _ = profile(ds, Path(tmp))
    draft = {
        "status": "plan",
        "name": "sales_clean",
        "description": "clean",
        "steps": [{"id": "trim", "op": "trim_whitespace", "params": {"columns": ["Region"]}}],
        "assumptions": ["Region_and_Sales_Rep is removed as requested."],
        "policy_requirements": [],
    }
    llm = ScriptedLLM()
    llm.queue(json.dumps(draft))

    class _NoRetriever:
        async def retrieve(self, *_: Any, **__: Any) -> Any:  # pragma: no cover - not reached
            raise AssertionError

    planner = PipelinePlanner(
        llm,
        _NoRetriever(),
        None,  # type: ignore[arg-type]
        PlannerConfig(
            max_attempts=2,
            max_tokens=1024,
            temperature=0,
            policy_top_k=1,
            policy_max_chars=1000,
            prompt_max_columns=50,
            structured_output="none",
            allowed_connections=(),
        ),
    )
    result = await planner.plan(
        PlannerInput(
            requirement="Remove Region_and_Sales_Rep and trim the Region values",
            snapshot=snapshot,
            profile={"columns": {}},
            workspace_id=uuid4(),
            document_ids=None,
            use_policies=False,
            directives=Directives(drops=["Region_and_Sales_Rep"]),
        )
    )
    out = None
    if result.spec is not None:
        from app.pipelines.validation import output_columns

        out = list(output_columns(result.spec, snapshot))
    return {
        "status": result.status,
        "inference_calls": result.trace.get("inference_calls"),
        "dropped": out is not None and "Region_and_Sales_Rep" not in out,
        "coverage": result.trace.get("coverage"),
        "findings": [f.code for f in result.findings],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["tuned", "holdout", "all"], default="all")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    suites = {"tuned": TUNED, "holdout": HOLDOUT, "all": TUNED + HOLDOUT}[args.suite]
    records = []
    with tempfile.TemporaryDirectory() as tmp:
        for factory in suites:
            ds = factory()
            report, _, ms = analyse(ds, Path(tmp))
            record = score(ds, report)
            record["suite"] = "holdout" if factory in HOLDOUT else "tuned"
            record["latency_ms"] = ms
            records.append(record)
    expected = sum(len(r["true_positives"]) + len(r["false_negatives"]) for r in records)
    found = sum(len(r["true_positives"]) for r in records)
    forbidden = sum(len(r["false_positives"]) for r in records)
    rec_expected = sum(
        len(o["expected_found"]) + len(o["expected_missing"])
        for r in records
        for o in r["recommendations"].values()
    )
    rec_found = sum(
        len(o["expected_found"]) for r in records for o in r["recommendations"].values()
    )
    summary = {
        "datasets": len(records),
        "expected_findings": expected,
        "recall": round(found / expected, 3) if expected else None,
        "false_positive_claims": forbidden,
        "recommendation_relevance": round(rec_found / rec_expected, 3) if rec_expected else None,
        "forbidden_recommendations": sum(
            len(o["forbidden_present"]) for r in records for o in r["recommendations"].values()
        ),
        "all_options_compile": all(
            o["compiles"] for r in records for o in r["recommendations"].values()
        ),
        "max_latency_ms": max(r["latency_ms"] for r in records),
        "decision_coverage": asyncio.run(coverage_case()),
        "inference_calls_for_analysis": 0,
    }
    report = {"summary": summary, "records": records}
    text = json.dumps(report, indent=1, default=str)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    ok = summary["false_positive_claims"] == 0 and summary["forbidden_recommendations"] == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
