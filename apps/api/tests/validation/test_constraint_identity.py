"""Constraint identity (validator 1.2.2): every constraint in a report has its own id.

Manual browser verification of the sales_data plan showed two different requirements with the
id REQ-1. Each extracted text restarted its numbering, so the first constraint of every
clarification answer was REQ-1 as well. Coverage verdicts were unaffected (they are computed per
constraint, not per id), but report identities and issue paths collided."""

from __future__ import annotations

from typing import Any

from app.compiler.analysis import snapshot_of
from app.validation import engine, synthetic
from app.validation.models import Constraint
from tests.validation.test_authorization import SALES, make_spec

KEPT = [n for n, _ in SALES if n != "Region_and_Sales_Rep"]
STEPS: list[dict[str, Any]] = [
    {
        "id": "clarified_cast_sale_date",
        "op": "cast_types",
        "params": {"casts": {"Sale_Date": "date"}, "on_error": "reject_row"},
    },
    {"id": "clarified_drop", "op": "select_columns", "params": {"columns": KEPT}},
]
CLARIFICATION = [  # what services.validation.clarification_texts passes on (no "Rejected:")
    "Accepted: Cast to date, reject unparseable rows (Convert Sale_Date to a date).",
    "Accepted: Remove Region_and_Sales_Rep (Remove the derived column Region_and_Sales_Rep).",
]
PLANNING = {"directives": {"rejected": [["validate_range", "Discount"]]}}


def report_for(
    clarification: list[str], citations: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    spec = make_spec(SALES, STEPS, citations=citations)
    data = engine.ValidationInput(
        spec=spec,
        spec_hash_ok=True,
        version=2,
        version_status="valid",
        requires_review=False,
        requirement="Prepare this dataset for sales and revenue analysis.",
        instructions=[],
        clarification=clarification,
        planning=PLANNING,
        policy_notes=[],
        dataset_snapshot={"kind": "dataset", "row_count": 1000, "columns": []},
        baseline_spec=None,
        snapshot=snapshot_of(spec),
    )
    prepared = engine.prepare(data, run_synthetic=False)
    prepared.runs = [synthetic.TargetRun("pandas", "passed")]
    return engine.finish(prepared, None)


def ids(report: dict[str, Any], section: str = "requirements") -> list[str]:
    return [i["constraint"]["id"] for i in report[section]]


def test_observed_sales_scenario_keeps_three_distinct_requirements() -> None:
    report = report_for(CLARIFICATION)
    reqs = report["requirements"]
    assert len(reqs) == 3
    assert len(set(ids(report))) == 3
    by_kind = {i["constraint"]["kind"]: i for i in reqs}
    assert set(by_kind) == {"cast", "drop_column", "rejected_operation"}
    assert by_kind["cast"]["constraint"]["columns"] == ["Sale_Date"]
    assert by_kind["drop_column"]["constraint"]["columns"] == ["Region_and_Sales_Rep"]
    assert by_kind["rejected_operation"]["constraint"]["params"] == {"op": "validate_range"}
    assert all(i["status"] == "satisfied" for i in reqs), reqs
    # provenance stays separate from identity
    assert by_kind["cast"]["constraint"]["source"] == "clarification"
    assert "Sale_Date" in by_kind["cast"]["constraint"]["text"]
    assert by_kind["drop_column"]["constraint"]["source"] == "clarification"
    assert by_kind["rejected_operation"]["constraint"]["source"] == "decision"
    assert by_kind["cast"]["evidence"] == ["clarified_cast_sale_date"]
    assert by_kind["drop_column"]["evidence"]  # the final output omits the column
    assert report["summary"]["blocking"] == 0
    assert report["summary"]["review"] == 0
    assert report["outcome"] == "ready_for_approval"


def test_identities_are_deterministic_and_namespaced_per_text() -> None:
    first, second = report_for(CLARIFICATION), report_for(CLARIFICATION)
    assert ids(first) == ids(second)
    assert ids(first) == ["CLR1-1", "CLR2-1", "DEC-reject-validate_range-Discount"]
    assert [i["fingerprint"] for i in first["issues"]] == [
        i["fingerprint"] for i in second["issues"]
    ]


def test_several_constraints_from_one_text_stay_individually_identifiable() -> None:
    text = (
        "Accepted: Cast Sale_Date to date and remove Region_and_Sales_Rep, "
        "and Quantity_Sold must be at least 0."
    )
    report = report_for([text])
    clr = [i for i in report["requirements"] if i["constraint"]["source"] == "clarification"]
    assert len(clr) >= 2
    assert len({i["constraint"]["id"] for i in clr}) == len(clr)
    assert all(i["constraint"]["id"].startswith("CLR1-") for i in clr)


def test_policy_statements_from_one_source_get_distinct_ids() -> None:
    citation = {
        "source_id": "P1",
        "origin": "provided",
        "document_name": "Sales policy",
        "requirement": "Quantity_Sold must be at least 0.",
        "excerpt": "Quantity_Sold must be at least 0. Unit_Price must never be negative.",
        "applied_in_steps": [],
    }
    report = report_for(CLARIFICATION, citations=[citation, {**citation}])
    pol = report["policies"]
    assert len(pol) >= 2
    pol_ids = ids(report, "policies")
    assert len(set(pol_ids)) == len(pol_ids)
    assert all(i["constraint"]["source_ref"] == "P1" for i in pol)  # provenance kept
    every = ids(report) + pol_ids
    assert len(set(every)) == len(every)


def test_unique_ids_suffixes_any_residual_repeat_deterministically() -> None:
    a = Constraint(id="DEC-drop-x", kind="drop_column", columns=["x"], source="decision")
    b = a.model_copy(update={"columns": ["y"]})
    c = a.model_copy(update={"id": "POL-P1-1", "source": "policy"})
    reqs, pols = engine.unique_ids([a, b], [c, c])
    assert [x.id for x in reqs + pols] == ["DEC-drop-x", "DEC-drop-x~2", "POL-P1-1", "POL-P1-1~2"]
    assert reqs[1].columns == ["y"]
