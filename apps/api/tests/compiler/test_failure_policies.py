"""Spec 1.1 pipeline-level failure policies, executed: pandas in-process (unit) and the shipped
PostgreSQL script against a live server (integration, cross-target). Expectations are written
by hand from the documented semantics (docs/compiler.md), never from a target's output.

Arithmetic under test: limit = floor(rows_read * bp / 10000); exceeded iff
rows_rejected * 10000 > rows_read * bp.
"""

from __future__ import annotations

import ast
import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from app.compiler.core import compile_spec
from app.core.config import get_settings
from app.pipelines import quality
from app.pipelines.spec import PipelineSpec
from tests.compiler import cases
from tests.compiler.fixtures import provenance
from tests.compiler.harness import run_pandas
from tests.compiler.sql_runner import run_sql

NOT_NULL = [{"id": "nn", "op": "validate_not_null", "params": {"columns": ["x"]}}]


def policy(mode: str, pct: float | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"failure_policy": mode, "rejected_rows_output": True}
    if pct is not None:
        out["rejection_threshold_percent"] = pct
    return out


def xspec(
    q: dict[str, Any], steps: list[dict[str, Any]] | None = None, **cols: Any
) -> PipelineSpec:
    columns = cols.get("columns") or [("x", "integer", True)]
    return cases.spec(columns, steps or NOT_NULL, spec_version="1.1", quality=q)


def rows(valid: int, null: int) -> str:
    """CSV with ``valid`` integers then ``null`` empty values (rejected by validate_not_null)."""
    return "x\n" + "".join(f"{i}\n" for i in range(valid)) + "\n" * null


@dataclass
class PolicyCase:
    name: str
    spec: PipelineSpec
    csv: str
    failure: str | None = None  # failing step id
    status: str = "succeeded"
    warnings: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


P = PolicyCase
POLICY_CASES: list[PolicyCase] = [
    # reject and continue: no percentage limit at all
    P(
        "continue_90pct_rejected",
        xspec(policy("reject_and_continue")),
        rows(1, 9),
        counts={"rows_read": 10, "rows_rejected": 9, "rows_written": 1},
    ),
    P(
        "continue_all_rejected",
        xspec(policy("reject_and_continue")),
        rows(0, 3),
        status="succeeded_with_warnings",
        warnings=["all_rows_rejected"],
        counts={"rows_read": 3, "rows_rejected": 3, "rows_written": 0},
    ),
    # reject and warn 5 % of 20 = 1 row
    P(
        "warn_at_limit",
        xspec(policy("reject_and_warn", 5)),
        rows(19, 1),
        counts={"rows_rejected": 1},
    ),
    P(
        "warn_above_limit",
        xspec(policy("reject_and_warn", 5)),
        rows(18, 2),
        status="succeeded_with_warnings",
        warnings=["rejection_threshold_exceeded"],
        counts={"rows_rejected": 2, "rows_written": 18},
    ),
    # reject and fail 5 % of 20 = 1 row
    P("fail_below_limit", xspec(policy("reject_and_fail_above_threshold", 5)), rows(20, 0)),
    P(
        "fail_at_limit",
        xspec(policy("reject_and_fail_above_threshold", 5)),
        rows(19, 1),
        counts={"rows_rejected": 1},
    ),
    P(
        "fail_above_limit",
        xspec(policy("reject_and_fail_above_threshold", 5)),
        rows(18, 2),
        failure="quality",
    ),
    # fractional: 2.5 % of 39 = 0.975 -> 0 permitted; of 40 = 1 permitted (actual runtime rows)
    P(
        "fractional_39_rows",
        xspec(policy("reject_and_fail_above_threshold", 2.5)),
        rows(38, 1),
        failure="quality",
    ),
    P(
        "fractional_40_rows",
        xspec(policy("reject_and_fail_above_threshold", 2.5)),
        rows(39, 1),
        counts={"rows_read": 40, "rows_rejected": 1},
    ),
    P(
        "fractional_0_29pct",
        xspec(policy("reject_and_fail_above_threshold", 0.29)),
        rows(689, 2),
        counts={"rows_read": 691, "rows_rejected": 2},
    ),  # floor(691 * 29 / 10000) = 2
    P(
        "fractional_0_29pct_over",
        xspec(policy("reject_and_fail_above_threshold", 0.29)),
        rows(686, 3),
        failure="quality",
    ),  # floor(689 * 29 / 10000) = 1
    # 0 % and 100 %
    P("zero_pct_clean", xspec(policy("reject_and_fail_above_threshold", 0)), rows(5, 0)),
    P(
        "zero_pct_one_rejected",
        xspec(policy("reject_and_fail_above_threshold", 0)),
        rows(4, 1),
        failure="quality",
    ),
    P(
        "hundred_pct_all_rejected",
        xspec(policy("reject_and_fail_above_threshold", 100)),
        rows(0, 4),
        status="succeeded_with_warnings",
        warnings=["all_rows_rejected"],
        counts={"rows_rejected": 4},
    ),
    # strict
    P("strict_clean", xspec(policy("strict")), rows(3, 0)),
    P("strict_one_violation", xspec(policy("strict")), rows(3, 1), failure="quality"),
    P(
        "strict_filter_is_not_a_violation",
        xspec(
            policy("strict"),
            [
                {
                    "id": "f",
                    "op": "filter_rows",
                    "params": {"conditions": [{"column": "x", "operator": "gt", "value": 0}]},
                },
                {"id": "d", "op": "remove_duplicates", "params": {"subset": None}},
            ],
        ),
        "x\n0\n1\n1\n2\n",
        counts={"rows_filtered": 1, "rows_deduplicated": 1, "rows_rejected": 0, "rows_written": 2},
    ),
    # zero-row input under every policy
    *[
        P(
            f"empty_input_{m}",
            xspec(policy(m, 5 if m in quality.THRESHOLD_MODES else None)),
            "x\n",
            status="succeeded_with_warnings",
            warnings=["empty_input"],
            counts={"rows_read": 0},
        )
        for m in (
            "reject_and_continue",
            "reject_and_warn",
            "reject_and_fail_above_threshold",
            "strict",
        )
    ],
    # everything filtered (not rejected): empty output warning
    P(
        "everything_filtered",
        xspec(
            policy("reject_and_continue"),
            [
                {
                    "id": "f",
                    "op": "filter_rows",
                    "params": {"conditions": [{"column": "x", "operator": "gt", "value": 99}]},
                },
            ],
        ),
        rows(3, 0),
        status="succeeded_with_warnings",
        warnings=["empty_output"],
        counts={"rows_filtered": 3, "rows_rejected": 0},
    ),
    # operation-level fail_pipeline wins over reject-and-continue
    P(
        "fail_pipeline_precedence",
        xspec(
            policy("reject_and_continue"),
            [
                {
                    "id": "nn",
                    "op": "validate_not_null",
                    "params": {"columns": ["x"], "on_failure": "fail_pipeline"},
                },
            ],
        ),
        rows(9, 1),
        failure="nn",
    ),
    # legacy spec 1.0 behaviour (float ratio) is unchanged
    P(
        "legacy_ratio_fails",
        cases.spec(
            [("x", "integer", True)],
            NOT_NULL,
            quality={"max_rejected_ratio": 0.05, "rejected_rows_output": True},
        ),
        rows(18, 2),
        failure="quality",
    ),
    P(
        "legacy_ratio_at_limit",
        cases.spec(
            [("x", "integer", True)],
            NOT_NULL,
            quality={"max_rejected_ratio": 0.05, "rejected_rows_output": True},
        ),
        rows(19, 1),
        counts={"rows_rejected": 1},
    ),
]

MULTI = xspec(
    policy("reject_and_continue"),
    [
        {"id": "nn", "op": "validate_not_null", "params": {"columns": ["a", "b"]}},
        {"id": "rng", "op": "validate_range", "params": {"column": "c", "min": 0}},
        {"id": "d", "op": "remove_duplicates", "params": {"subset": ["a"]}},
    ],
    columns=[("a", "string", True), ("b", "string", True), ("c", "integer", True)],
)
MULTI_CSV = "a,b,c\n,,-1\nk,v,5\nk,w,6\nz,y,-3\nq,r,x1\n"


def _check(case: PolicyCase, result: dict[str, Any], summary: dict[str, Any] | None) -> None:
    if case.failure:
        assert result["failure"] is not None, summary
        assert result["output"] == []
        return
    assert result["failure"] is None, result["failure"]
    assert summary is not None
    assert summary["status"] == case.status
    assert [w["code"] for w in summary["warnings"]] == case.warnings
    for key, value in case.counts.items():
        assert summary[key] == value, (key, summary)


@pytest.mark.parametrize("case", POLICY_CASES, ids=[c.name for c in POLICY_CASES])
def test_pandas_failure_policies(case: PolicyCase, tmp_path: Path) -> None:
    result = run_pandas(case.spec, case.csv, tmp_path)
    if case.failure:
        assert result["failure"][0] == case.failure, result["failure"]
        assert not (result["dir"] / "out.csv").exists()  # nothing published
        if case.failure == "quality":
            assert result["details"]["rows_rejected"] >= 1  # diagnostics kept (counts only)
    _check(case, result, result["summary"])


def test_threshold_warning_is_machine_readable(tmp_path: Path) -> None:
    result = run_pandas(xspec(policy("reject_and_warn", 5)), rows(18, 2), tmp_path)
    warning = result["summary"]["warnings"][0]
    assert warning == {
        "code": "rejection_threshold_exceeded",
        "message": "2 of 20 rows rejected, above the warning threshold of 5% (1 rows).",
        "rows_rejected": 2,
        "limit_rows": 1,
        "threshold_percent": "5",
    }
    failed = run_pandas(xspec(policy("reject_and_fail_above_threshold", 5)), rows(18, 2), tmp_path)
    assert failed["details"] == {
        "rows_read": 20,
        "rows_rejected": 2,
        "rejections": {"nn": {"null in x": 2}},
        "limit_rows": 1,
        "threshold_percent": "5",
    }


def test_each_record_is_rejected_once_with_diagnostics(tmp_path: Path) -> None:
    result = run_pandas(MULTI, MULTI_CSV, tmp_path)
    s = result["summary"]
    # row 1 violates not-null (a and b) and the range: rejected once, at the first step.
    # row 5 has an unparseable c: rejected at input. row 3 is a duplicate of a=k (dedup).
    assert s["rows_read"] == 5
    assert s["rows_rejected"] == 3
    assert s["rows_deduplicated"] == 1
    assert s["rows_written"] == 1
    assert s["rejections"] == {
        "input": {"invalid integer in column c": 1},
        "nn": {"null in a, b": 1},
        "rng": {"c out of range": 1},
    }
    by_row = {int(r["input_row"]): r for r in result["rejected"]}
    assert len(by_row) == len(result["rejected"]) == 3
    assert (by_row[1]["step_id"], by_row[1]["affected_column"]) == ("nn", "a")
    assert by_row[1]["original_record"] == {"a": None, "b": None, "c": "-1"}
    assert (by_row[4]["step_id"], by_row[4]["affected_column"]) == ("rng", "c")
    assert by_row[5]["affected_column"] == "c"
    assert by_row[5]["original_record"] == {"a": "q", "b": "r", "c": "x1"}


def test_quality_arithmetic_matches_runtime_formula() -> None:
    for rows_read in (0, 1, 7, 20, 39, 40, 691, 10**12 + 7):
        for bp in (0, 1, 29, 250, 500, 9999, 10000):
            limit = quality.rejection_limit(rows_read, bp)
            assert not quality.threshold_exceeded(limit, rows_read, bp)
            if limit < rows_read:
                assert quality.threshold_exceeded(limit + 1, rows_read, bp)
    assert quality.summary(xspec(policy("reject_and_warn", 5)).quality, 1000)["triggered_at"] == 51
    assert (
        quality.summary(xspec(policy("reject_and_warn", 100)).quality, 10)["triggered_at"] is None
    )
    assert quality.summary(xspec(policy("strict")).quality, None)["rejection_limit"] is None


def test_strictness_order() -> None:
    q = lambda m, p=None: xspec(policy(m, p)).quality  # noqa: E731
    assert quality.at_least_as_strict(q("strict"), q("reject_and_fail_above_threshold", 0))
    assert quality.at_least_as_strict(
        q("reject_and_fail_above_threshold", 1), q("reject_and_fail_above_threshold", 5)
    )
    assert not quality.at_least_as_strict(
        q("reject_and_fail_above_threshold", 5), q("reject_and_fail_above_threshold", 1)
    )
    assert not quality.at_least_as_strict(
        q("reject_and_warn", 1), q("reject_and_fail_above_threshold", 50)
    )
    assert not quality.at_least_as_strict(q("reject_and_continue"), q("reject_and_warn", 5))


def test_yaml_and_pyspark_carry_the_same_policy() -> None:
    spec = xspec(policy("reject_and_fail_above_threshold", 2.5))
    doc = yaml.safe_load(compile_spec(spec, "yaml", provenance()).files["pipeline.yaml"])
    assert doc["quality"] == spec.model_dump(mode="json")["quality"]
    assert doc["failure_policy"]["threshold_basis_points"] == 250
    assert "10000" in doc["failure_policy"]["exceeded_when"]
    spark = compile_spec(spec, "pyspark", provenance()).files
    ast.parse(spark["pipeline_spark.py"])
    ast.parse(spark["datapilot_spark_runtime.py"])
    assert "'threshold_basis_points': 250" in spark["pipeline_spark.py"]
    assert "apply_failure_policy" in spark["pipeline_spark.py"]


def test_manifest_records_the_policy() -> None:
    out = compile_spec(xspec(policy("strict")), "pandas", provenance())
    assert out.manifest["failure_policy"] == {"mode": "strict"}
    assert out.manifest["spec_version"] == "1.1"
    assert "Strict validation" in out.package_files["README.md"]


# ----------------------------------------------------------------------- PostgreSQL (live)

integration = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("DATAPILOT_INTEGRATION") != "1",
        reason="set DATAPILOT_INTEGRATION=1 with PostgreSQL running",
    ),
]


def _sql(spec: PipelineSpec, csv_text: str) -> dict[str, Any]:
    out = compile_spec(spec, "sql", provenance())
    return asyncio.run(
        run_sql(get_settings(), out.files["pipeline.sql"], out.files["load_input.sql"], csv_text)
    )


@pytest.mark.parametrize("case", POLICY_CASES, ids=[c.name for c in POLICY_CASES])
@pytest.mark.integration
@pytest.mark.skipif(os.getenv("DATAPILOT_INTEGRATION") != "1", reason="needs PostgreSQL")
def test_sql_failure_policies_match_pandas(case: PolicyCase, tmp_path: Path) -> None:
    result = _sql(case.spec, case.csv)
    if case.failure:
        marker = "quality failed" if case.failure == "quality" else f"step {case.failure} failed"
        assert result["failure"] is not None
        assert marker in result["failure"], result["failure"]
    _check(case, result, result["summary"])
    if not case.failure:
        pandas = run_pandas(case.spec, case.csv, tmp_path)["summary"]
        keys = (
            "status",
            "rows_read",
            "rows_written",
            "rows_rejected",
            "rows_filtered",
            "rows_deduplicated",
            "warnings",
            "rejections",
        )
        assert {k: result["summary"][k] for k in keys} == {k: pandas[k] for k in keys}


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("DATAPILOT_INTEGRATION") != "1", reason="needs PostgreSQL")
def test_sql_rejection_diagnostics_match_pandas(tmp_path: Path) -> None:
    sql = _sql(MULTI, MULTI_CSV)
    pandas = run_pandas(MULTI, MULTI_CSV, tmp_path)
    fields = ("step_id", "affected_column", "reason", "original_record")
    got = {r["input_row"]: tuple(r[f] for f in fields) for r in sql["rejected"]}
    want = {int(r["input_row"]): tuple(r[f] for f in fields) for r in pandas["rejected"]}
    assert got == want
    assert sql["summary"]["rows_deduplicated"] == 1
