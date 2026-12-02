"""M4.1 data intelligence: record-level analysis, schema-only observations, recommendations and
decisions (pure; no database, no model)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from app.intelligence.analysis import Budget
from app.intelligence.decisions import Directives, enforce, explicit_columns, verify
from app.intelligence.metadata import analyze_metadata
from app.intelligence.models import IntelligenceReport
from app.intelligence.recommend import build_set, detect_objective, detect_target
from app.pipelines import clarify
from app.pipelines.clarify import ClarificationAnswer
from app.pipelines.sources import SchemaSourceInput, schema_snapshot
from app.pipelines.spec import PipelineSpec
from evals.data_intelligence import analyse, profile
from evals.intelligence_datasets import (
    HOLDOUT,
    TUNED,
    Synthetic,
    correlated,
    hr,
    nulls,
    sales,
    sales_coincidental,
)

SALES_COLUMNS = [
    "Product_ID", "Sale_Date", "Sales_Rep", "Region", "Sales_Amount", "Quantity_Sold",
    "Product_Category", "Unit_Cost", "Unit_Price", "Customer_Type", "Discount",
    "Payment_Method", "Sales_Channel", "Region_and_Sales_Rep",
]  # fmt: skip


def _ids(report: IntelligenceReport) -> set[str]:
    return {f.id for f in report.findings}


@pytest.mark.parametrize("factory", TUNED, ids=[f.__name__ for f in TUNED])
def test_expected_findings_and_no_false_claims(factory: object, tmp_path: Path) -> None:
    ds: Synthetic = factory()  # type: ignore[operator]
    report, _, _ = analyse(ds, tmp_path)
    ids = _ids(report)
    assert ds.expect <= ids, ds.expect - ids
    assert not (ds.forbid & ids), ds.forbid & ids
    assert report.complete
    assert report.rows_analyzed == report.rows_total  # small datasets: every row checked


def test_true_composite_is_record_verified_with_evidence(tmp_path: Path) -> None:
    report, _, _ = analyse(sales(), tmp_path)
    finding = report.finding("derived:Region_and_Sales_Rep")
    assert finding is not None
    assert finding.basis == "record_verified"
    assert finding.confidence == "high"
    assert finding.details["parts"] == ["Region", "Sales_Rep"]
    assert finding.details["separators"] == ["-"]
    assert finding.details["match_rows"] == finding.details["compared_rows"] == 1000
    assert finding.coverage.method == "all_rows"
    # No raw values anywhere in the finding (only names, counts, the separator).
    text = finding.model_dump_json()
    assert "North" not in text
    assert "Ann" not in text


def test_coincidental_cardinality_is_not_called_redundant(tmp_path: Path) -> None:
    """Same names and the same 4 x 5 = 20 distinct values, but the values are not built from
    the parts: no redundancy claim, no drop recommendation, and an explicit 'not confirmed'."""
    report, _, _ = analyse(sales_coincidental(), tmp_path)
    assert "derived:Region_and_Sales_Rep" not in _ids(report)
    unconfirmed = report.finding("composite_unconfirmed:Region_and_Sales_Rep")
    assert unconfirmed is not None
    assert unconfirmed.severity == "info"
    for objective in ("sales_analysis", "general_cleaning", "ml_features", "reporting"):
        recs = build_set(report, "", objective, None).recommendations  # type: ignore[arg-type]
        assert not any(r.id == "rec_drop_region_and_sales_rep" for r in recs)


def test_correlated_columns_are_never_removed(tmp_path: Path) -> None:
    report, _, _ = analyse(correlated(), tmp_path)
    corr = report.finding("corr:height_cm|weight_kg")
    assert corr is not None
    assert corr.basis == "statistical"
    for objective in ("ml_features", "general_cleaning", "sales_analysis"):
        recs = build_set(report, "", objective, None).recommendations  # type: ignore[arg-type]
        rec = next(r for r in recs if r.id == "rec_corr_height_cm_weight_kg")
        assert rec.kind == "advisory"
        assert rec.options == []  # nothing to accept: no transformation exists
        dropped = {c for r in recs for o in r.options for c in o.effect.drop_columns}
        assert not dropped & {"height_cm", "weight_kg"}


def test_nulls_in_parts_are_excluded_and_disclosed(tmp_path: Path) -> None:
    report, _, _ = analyse(nulls(), tmp_path)
    finding = report.finding("derived:site_zone")
    assert finding is not None
    assert finding.details["compared_rows"] < 500
    assert any("missing value" in lim for lim in finding.limitations)
    assert any("separator" not in lim for lim in finding.limitations)


def test_high_cardinality_determinants_are_not_reported(tmp_path: Path) -> None:
    report, _, _ = analyse(hr(), tmp_path)
    fds = [f for f in report.findings if f.kind == "functional_dependency"]
    assert fds
    assert all(f.related[0] != "employee_id" for f in fds)  # unique ids determine everything
    assert report.finding("fd:department->division") is not None
    assert all(
        f.basis == "record_verified" and "not a proven" in " ".join(f.limitations) for f in fds
    )


def test_semantic_recommendations_for_dates_percentages_and_identifiers(tmp_path: Path) -> None:
    report, _, _ = analyse(hr(), tmp_path)
    semantics = {c.name: c.semantic for c in report.columns}
    assert semantics["hire_date"] == "date_text"
    assert semantics["bonus_pct"] == "percentage"
    assert semantics["employee_id"] == "identifier"
    recs = {r.id: r for r in build_set(report, "", "ml_features", None).recommendations}
    cast = recs["rec_cast_hire_date"]
    assert cast.requires_approval
    assert "change_type" in cast.consequences
    assert cast.options[0].effect.steps[0]["params"] == {
        "casts": {"hire_date": "date"},
        "on_error": "reject_row",
    }
    assert recs["rec_drop_id_employee_id"].requires_approval
    assert recs["rec_range_bonus_pct"].options[0].effect.steps[0]["params"]["max"] == 1


def test_objectives_change_recommendations(tmp_path: Path) -> None:
    report, _, _ = analyse(hr(), tmp_path)
    by = {
        o: {r.id: r for r in build_set(report, "", o, None).recommendations}  # type: ignore[arg-type]
        for o in ("ml_features", "reporting", "forecasting", "general_cleaning")
    }
    assert "rec_drop_id_employee_id" in by["ml_features"]
    assert "rec_drop_id_employee_id" not in by["reporting"]  # a key for reporting
    assert (
        by["forecasting"]["rec_cast_hire_date"].priority
        < by["ml_features"]["rec_cast_hire_date"].priority
    )
    ml_missing = by["ml_features"]["rec_missing_salary"].options[0].effect.steps[0]
    report_missing = by["reporting"]["rec_missing_salary"].options[0].effect.steps[0]
    assert ml_missing["params"]["strategy"] == "fill_median"  # imputation for features
    assert report_missing["op"] == "validate_not_null"  # set aside, never invented, for reporting
    assert "rec_range_bonus_pct" not in by["general_cleaning"]


def test_target_leakage_for_ml(tmp_path: Path) -> None:
    report, _, _ = analyse(sales(), tmp_path)
    rset = build_set(report, "prepare features to predict Sales_Amount", None, None)
    assert rset.objective == "ml_features"
    assert rset.target_column == "Sales_Amount"
    leakage = [r for r in rset.recommendations if r.id.startswith("rec_leakage_")]
    assert {r.id for r in leakage} == {"rec_leakage_quantity_sold", "rec_leakage_unit_price"}
    assert all(r.requires_approval and r.priority == 1 for r in leakage)


def test_unsupported_recommendations_are_disclosed_not_approximated(tmp_path: Path) -> None:
    report, _, _ = analyse(HOLDOUT[0](), tmp_path)  # orders: case variants, arithmetic rule
    recs = build_set(report, "", "sales_analysis", None).recommendations
    unsupported = {r.id: r for r in recs if not r.supported}
    assert {"rec_case_status", "rec_arith_amount"} <= set(unsupported)
    assert all(r.unsupported_reason and r.options == [] for r in unsupported.values())


def test_budget_exhaustion_is_explicit(tmp_path: Path) -> None:
    report, _, _ = analyse(sales(), tmp_path, Budget(max_checks=150))
    assert not report.complete
    assert any("candidate-check budget" in reason for reason in report.incomplete)
    assert report.resources["candidate_checks"] <= 150


def test_sampling_never_claims_full_coverage(tmp_path: Path) -> None:
    report, _, _ = analyse(sales(), tmp_path, Budget(max_rows=250))
    assert report.sampled
    assert report.rows_analyzed == 250
    finding = report.finding("derived:Region_and_Sales_Rep")
    assert finding is not None
    assert finding.coverage.sampled
    assert finding.coverage.method == "systematic_sample"
    assert finding.confidence == "medium"  # never "high" from a sample
    assert any("not verified for the remaining rows" in lim for lim in finding.limitations)


def test_schema_only_never_fabricates_record_evidence() -> None:
    schema = SchemaSourceInput.model_validate(
        {
            "name": "sales_data",
            "row_count": 1000,
            "columns": [
                {
                    "name": n,
                    "type": "string"
                    if n in {"Sale_Date", "Region", "Sales_Rep", "Region_and_Sales_Rep"}
                    else "float",
                }
                for n in SALES_COLUMNS
            ],
        }
    )
    snapshot, prof = schema_snapshot(schema)
    report = analyze_metadata(snapshot, prof)
    assert report.rows_analyzed == 0
    assert report.source_kind == "schema"
    assert all(f.basis in {"name_heuristic", "metadata"} for f in report.findings)
    assert all(f.coverage.rows_analyzed == 0 for f in report.findings)
    derived = report.finding("derived:Region_and_Sales_Rep")
    assert derived is not None
    assert "unverified" in derived.title
    recs = build_set(report, "", "sales_analysis", None).recommendations
    drop = next(r for r in recs if r.id == "rec_drop_region_and_sales_rep")
    assert drop.basis == "name_heuristic"
    assert drop.confidence == "low"
    assert "no records were checked" in drop.why


def test_objective_and_target_detection() -> None:
    assert detect_objective("Prepare this dataset for sales analysis") == "sales_analysis"
    assert detect_objective("forecast weekly demand") == "forecasting"
    assert detect_objective("build ML features") == "ml_features"
    assert detect_objective("feed the BI dashboard") == "reporting"
    assert detect_objective("clean it up") == "general_cleaning"
    assert detect_objective("load to postgres") is None
    assert detect_target("predict Sales_Amount from the rest", SALES_COLUMNS) == "Sales_Amount"


# ---------------------------------------------------------------------- decisions


def _snapshot(tmp_path: Path) -> object:
    _, snapshot, _ = profile(sales(), tmp_path)
    return snapshot


@pytest.mark.parametrize(
    ("text", "drops", "keeps"),
    [
        ("remove the Region_and_Sales_Rep column", ["Region_and_Sales_Rep"], []),
        (
            "Drop Region_and_Sales_Rep and Discount, then load it",
            ["Region_and_Sales_Rep", "Discount"],
            [],
        ),
        ("drop rows where Discount is missing", [], []),
        ("remove whitespace from Region", [], []),
        ("remove duplicates on Product_ID", [], []),
        ("keep all columns except Region_and_Sales_Rep", ["Region_and_Sales_Rep"], []),
        ("restore Region_and_Sales_Rep", [], ["Region_and_Sales_Rep"]),
        ("keep only Region and Sales_Rep", [], []),
        ("validate Unit_Price is positive", [], []),
    ],
)
def test_explicit_instructions(
    text: str, drops: list[str], keeps: list[str], tmp_path: Path
) -> None:
    assert explicit_columns(text, _snapshot(tmp_path)) == (drops, keeps)  # type: ignore[arg-type]


def _spec(snapshot: object, steps: list[dict[str, object]]) -> PipelineSpec:
    return PipelineSpec.model_validate(
        {
            "spec_version": "1.0",
            "metadata": {"name": "t_plan", "source_requirement": "t", "generated_by": "llm"},
            "source": {"type": "csv", "dataset_id": snapshot.dataset_id},  # type: ignore[attr-defined]
            "schema": {
                "columns": [{"name": n, "type": t, "nullable": nl} for n, t, nl in snapshot.columns]
            },  # type: ignore[attr-defined]
            "steps": steps,
            "output": {"type": "managed_dataset", "dataset_name": "out"},
        }
    )


def test_enforce_appends_or_narrows_selection_and_verify_passes(tmp_path: Path) -> None:
    from app.intelligence.decisions import STEP

    snapshot = _snapshot(tmp_path)
    d = Directives(drops=["Region_and_Sales_Rep"])
    model = [
        STEP.validate_python(
            {"id": "t", "op": "trim_whitespace", "params": {"columns": ["Region"]}}
        )
    ]
    steps, findings = enforce(model, snapshot, d)  # type: ignore[arg-type]
    assert steps[-1].op == "select_columns"
    assert "Region_and_Sales_Rep" not in steps[-1].params.columns
    assert [f.code for f in findings] == ["decision_enforced"]
    assert verify(_spec(snapshot, [s.model_dump(mode="json") for s in steps]), snapshot, d) == []  # type: ignore[arg-type]
    # A model selection that kept the column is narrowed instead of a second selection.
    model.append(
        STEP.validate_python(
            {
                "id": "sel",
                "op": "select_columns",
                "params": {"columns": ["Region", "Region_and_Sales_Rep"]},
            }
        )
    )
    steps, _ = enforce(model, snapshot, d)  # type: ignore[arg-type]
    assert [s.id for s in steps] == ["t", "sel"]
    assert steps[-1].params.columns == ["Region"]


def test_rejected_decisions_are_removed_restored_and_verified(tmp_path: Path) -> None:
    from app.intelligence.decisions import STEP

    snapshot = _snapshot(tmp_path)
    d = Directives(retained=["Region_and_Sales_Rep"], rejected=[("cast_types", "Sale_Date")])
    model = [
        STEP.validate_python(
            {
                "id": "c",
                "op": "cast_types",
                "params": {"casts": {"Sale_Date": "date", "Product_ID": "string"}},
            }
        ),
        STEP.validate_python(
            {"id": "sel", "op": "select_columns", "params": {"columns": ["Region", "Sale_Date"]}}
        ),
    ]
    steps, findings = enforce(model, snapshot, d)  # type: ignore[arg-type]
    assert steps[0].params.casts == {"Product_ID": "string"}
    assert steps[-1].params.columns == ["Sale_Date", "Region", "Region_and_Sales_Rep"]
    assert {f.code for f in findings} == {
        "rejected_recommendation_removed",
        "rejected_recommendation_restored",
    }
    # verify() flags violations that were not corrected.
    bad = _spec(snapshot, [m.model_dump(mode="json") for m in model])  # type: ignore[arg-type]
    codes = [f.code for f in verify(bad, snapshot, d)]  # type: ignore[arg-type]
    assert codes.count("rejected_decision_applied") == 2


def test_accepted_steps_missing_or_reordered_are_errors(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path)
    trim = {"id": "a", "op": "trim_whitespace", "params": {"columns": ["Region"]}}
    cast = {
        "id": "b",
        "op": "cast_types",
        "params": {"casts": {"Sale_Date": "date"}, "on_error": "reject_row"},
    }
    d = Directives(accepted_steps=[trim, cast])
    assert [f.code for f in verify(_spec(snapshot, [trim]), snapshot, d)] == [
        "decision_not_represented"
    ]  # type: ignore[arg-type]
    assert [f.code for f in verify(_spec(snapshot, [cast, trim]), snapshot, d)] == [
        "decision_order_changed"
    ]  # type: ignore[arg-type]
    assert verify(_spec(snapshot, [trim, cast]), snapshot, d) == []  # type: ignore[arg-type]


def test_recommendation_answers_resolve_to_steps_and_never_preapprove(tmp_path: Path) -> None:
    report, snapshot, _ = analyse(sales(), tmp_path)
    recs = build_set(report, "", "sales_analysis", None).recommendations
    questions = clarify.recommendation_questions(recs, snapshot, [], set())
    by_id = {q.id: q for q in questions}
    drop, cast = by_id["rec_drop_region_and_sales_rep"], by_id["rec_cast_sale_date"]
    assert drop.suggested == []
    assert cast.suggested == []
    resolution = clarify.resolve(
        questions,
        [
            ClarificationAnswer(question_id=drop.id, values=["accept"]),
            ClarificationAnswer(question_id=cast.id, values=["reject"]),
        ],
        snapshot,
    )
    d = resolution.directives
    assert d.drops == ["Region_and_Sales_Rep"]
    assert ("cast_types", "Sale_Date") in d.rejected
    assert resolution.pre_steps == []  # the drop is a final selection, the cast was rejected
    decisions = {r["recommendation_id"]: r["decision"] for r in d.records}
    assert decisions[drop.id] == "accepted"
    assert decisions[cast.id] == "rejected"
    assert all(v == "undecided" for k, v in decisions.items() if k not in {drop.id, cast.id})


def test_stale_and_conflicting_answers_are_refused(tmp_path: Path) -> None:
    report, snapshot, _ = analyse(sales(), tmp_path)
    recs = build_set(report, "", "sales_analysis", None).recommendations
    questions = clarify.recommendation_questions(recs, snapshot, [], set())
    drop = next(q for q in questions if q.id == "rec_drop_region_and_sales_rep")
    changed = snapshot.__class__(**{**snapshot.__dict__, "fingerprint": "0" * 64})  # type: ignore[arg-type]
    with pytest.raises(clarify.StaleRecommendationError):
        clarify.resolve(
            [drop], [ClarificationAnswer(question_id=drop.id, values=["accept"])], changed
        )
    keep = clarify.detect("keep the relevant columns only", snapshot)[0]
    with pytest.raises(clarify.AnswerError, match="agree"):
        clarify.resolve(
            [keep, drop],
            [
                ClarificationAnswer(question_id="keep_columns", values=["Region"]),
                ClarificationAnswer(question_id=drop.id, values=["reject"]),
            ],
            snapshot,
        )


def test_large_input_stays_within_budget(tmp_path: Path) -> None:
    """60 columns x 5,000 rows of random data: the analysis respects its limits and reports
    no relationships that random data does not have."""
    rng = random.Random(1)
    rows = [
        {f"c{i}": rng.choice(["a", "b", "c", "d"]) if i % 2 else rng.random() for i in range(60)}
        for _ in range(5000)
    ]
    ds = Synthetic("wide", rows, {f"c{i}": "string" if i % 2 else "float" for i in range(60)})
    report, _, ms = analyse(ds, tmp_path, Budget(max_rows=2000, time_seconds=5.0))
    assert report.rows_analyzed == 2000
    assert ms < 10_000
    relationships = {
        "derived_composite",
        "duplicate_column",
        "functional_dependency",
        "arithmetic_relationship",
        "high_correlation",
    }
    claims = {f.kind for f in report.findings} & relationships
    assert claims == set()


def test_composite_recommendation_describes_only_what_the_evidence_shows(tmp_path: Path) -> None:
    report, _, _ = analyse(sales(), tmp_path)
    for objective in ("sales_analysis", "reporting", "ml_features"):
        recs = build_set(report, "", objective, None).recommendations  # type: ignore[arg-type]
        drop = next(r for r in recs if r.id == "rec_drop_region_and_sales_rep")
        assert "double counting" not in drop.why
        assert "In the analysed rows, Region_and_Sales_Rep equals a combination of" in drop.why
        assert "not proof the column is unneeded" in drop.why
        assert "business decision" in drop.why
        assert drop.requires_approval
