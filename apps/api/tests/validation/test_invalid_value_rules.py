"""Validator 1.4.0: invalid-value handling of conversions, prohibited operations and explicit
output names. The first case reproduces an observed plan (sales_quality_test_output_pipeline v1)
whose REQ-2 and REQ-4 were reported as not parsed by validator 1.3.0."""

from __future__ import annotations

from typing import Any

import pytest

from app.compiler.analysis import snapshot_of
from app.pipelines.spec import PipelineSpec
from app.validation import engine, synthetic
from app.validation.extract import extract

COLUMNS = [
    ("Product_ID", "integer"), ("Sale_Date", "string"), ("Sales_Rep", "string"),
    ("Region", "string"), ("Sales_Amount", "float"), ("Quantity_Sold", "integer"),
    ("Product_Category", "string"), ("Unit_Cost", "float"), ("Unit_Price", "float"),
    ("Customer_Type", "string"), ("Discount", "float"), ("Payment_Method", "string"),
    ("Sales_Channel", "string"), ("Region_and_Sales_Rep", "string"),
]  # fmt: skip
KEPT = [n for n, _ in COLUMNS if n != "Region_and_Sales_Rep"]

REQUIREMENT = (
    "Prepare this dataset for sales and revenue analysis. "
    "1. Convert Sale_Date from string to date. "
    "2. Reject individual records containing invalid or unparseable Sale_Date values. "
    "3. Remove Region_and_Sales_Rep while retaining all other columns. "
    "4. Preserve all other values and data types. "
    "5. Do not perform any additional transformations, imputation, filtering or deduplication. "
    "6. Continue processing valid records regardless of the rejection rate. "
    "7. Save the output as sales_quality_test_output."
)


def cast(on_error: str = "reject_row") -> dict[str, Any]:
    return {
        "id": "cast_sale_date_to_date",
        "op": "cast_types",
        "params": {"casts": {"Sale_Date": "date"}, "on_error": on_error},
    }


def select(step_id: str = "remove_region_and_sales_rep") -> dict[str, Any]:
    return {"id": step_id, "op": "select_columns", "params": {"columns": KEPT}}


def spec(steps: list[dict[str, Any]], name: str = "sales_quality_test_output") -> PipelineSpec:
    return PipelineSpec.model_validate(
        {
            "spec_version": "1.1",
            "metadata": {"name": "sales", "source_requirement": "r", "generated_by": "llm"},
            "source": {"type": "csv", "dataset_id": "00000000-0000-4000-8000-000000000001"},
            "schema": {"columns": [{"name": n, "type": t, "nullable": True} for n, t in COLUMNS]},
            "steps": steps,
            "output": {"type": "managed_dataset", "dataset_name": name},
            "quality": {"failure_policy": "reject_and_continue"},
        }
    )


def run(s: PipelineSpec, requirement: str = REQUIREMENT) -> dict[str, Any]:
    data = engine.ValidationInput(
        spec=s,
        spec_hash_ok=True,
        version=1,
        version_status="valid",
        requires_review=False,
        requirement=requirement,
        instructions=[],
        clarification=[],
        planning={},
        policy_notes=[],
        dataset_snapshot={"kind": "dataset", "row_count": 1000, "columns": []},
        baseline_spec=None,
        snapshot=snapshot_of(s),
    )
    prepared = engine.prepare(data, run_synthetic=False)
    prepared.runs = [synthetic.TargetRun("pandas", "passed")]
    return engine.finish(prepared, None)


def items(report: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [i for i in report["requirements"] if i["constraint"]["kind"] == kind]


def issue_codes(report: dict[str, Any]) -> set[str]:
    return {i["code"] for i in report["issues"]}


def test_observed_requirements_are_now_parsed() -> None:
    names = [n for n, _ in COLUMNS]
    found = extract(REQUIREMENT, [(n, t) for n, t in COLUMNS], source="requirement")
    kinds = {c.kind for c in found}
    assert "unparsed" not in kinds, [c.text for c in found if c.kind == "unparsed"]
    on_error = next(c for c in found if c.kind == "cast_on_error")
    assert on_error.columns == ["Sale_Date"]
    assert on_error.params == {"on_error": "reject_row"}
    prohibited = next(c for c in found if c.kind == "prohibited_operation")
    assert prohibited.params == {
        "ops": ["handle_missing", "filter_rows", "remove_duplicates"],
        "others": True,
    }
    assert not any(c.kind in {"dedupe", "filter", "fill_missing"} for c in found)
    assert next(c for c in found if c.kind == "output_name").params == {
        "name": "sales_quality_test_output"
    }
    assert names  # schema used for column resolution


def test_observed_plan_satisfies_every_rule_but_keeps_the_redundancy_warning() -> None:
    report = run(spec([cast(), select(), select("output_sales_quality_test_output")]))
    statuses = {i["constraint"]["kind"]: i["status"] for i in report["requirements"]}
    assert statuses["cast_on_error"] == "satisfied"
    assert statuses["prohibited_operation"] == "satisfied"
    assert statuses["output_name"] == "satisfied"
    assert "not_parsed" not in issue_codes(report)
    assert "redundant_step" in issue_codes(report)
    assert report["outcome"] == "ready_for_approval"


def test_the_same_plan_without_the_redundant_projection_is_ready() -> None:
    report = run(spec([cast(), select()]))
    assert report["outcome"] == "ready_for_approval"
    assert not [i for i in report["issues"] if i["severity"] in {"blocking", "review"}]


@pytest.mark.parametrize("on_error", ["set_null", "fail_pipeline"])
def test_cast_without_row_rejection_violates_an_explicit_rejection(on_error: str) -> None:
    report = run(spec([cast(on_error), select()]))
    item = items(report, "cast_on_error")[0]
    assert item["status"] == "violated"
    assert item["code"] == "incorrect_failure_behaviour"
    assert report["outcome"] == "validation_failed"


def test_reject_and_continue_policy_alone_does_not_satisfy_invalid_value_rejection() -> None:
    """No cast at all: the pipeline-level policy is reject-and-continue, yet nothing defines or
    rejects invalid Sale_Date values; never reported as satisfied."""
    report = run(spec([select()]))
    item = items(report, "cast_on_error")[0]
    assert item["status"] == "not_verifiable"
    assert report["outcome"] != "ready_for_approval"


@pytest.mark.parametrize(
    ("step", "label"),
    [
        (
            {
                "id": "dedupe",
                "op": "remove_duplicates",
                "params": {"subset": ["Product_ID"], "keep": "first"},
            },
            "remove_duplicates",
        ),
        (
            {
                "id": "fill",
                "op": "handle_missing",
                "params": {"columns": ["Discount"], "strategy": "fill_median"},
            },
            "handle_missing",
        ),
        (
            {
                "id": "only_online",
                "op": "filter_rows",
                "params": {
                    "conditions": [{"column": "Sales_Channel", "operator": "eq", "value": "Online"}]
                },
            },
            "filter_rows",
        ),
        (
            {
                "id": "trim",
                "op": "trim_whitespace",
                "params": {"columns": ["Sales_Rep"]},
            },
            "trim_whitespace",
        ),
    ],
)
def test_prohibited_or_unrequested_operations_are_violations(
    step: dict[str, Any], label: str
) -> None:
    report = run(spec([cast(), step, select()]))
    item = items(report, "prohibited_operation")[0]
    assert item["status"] == "violated", item
    assert step["id"] in item["evidence"]
    assert label in item["message"]
    assert report["outcome"] == "validation_failed"


def test_requested_operation_conflicting_with_a_prohibition_needs_review() -> None:
    requirement = "Remove duplicate rows by Product_ID. Do not perform any deduplication."
    s = spec(
        [
            {
                "id": "d",
                "op": "remove_duplicates",
                "params": {"subset": ["Product_ID"], "keep": "first"},
            }
        ]
    )
    report = run(s, requirement)
    item = items(report, "prohibited_operation")[0]
    assert item["status"] == "ambiguous"
    assert item["code"] == "conflicting_requirements"


def test_wrong_output_name_is_a_violation() -> None:
    report = run(spec([cast(), select()], name="sales_clean"))
    item = items(report, "output_name")[0]
    assert item["status"] == "violated"
    assert item["code"] == "incorrect_output_name"


@pytest.mark.parametrize(
    ("sentence", "on_error"),
    [
        ("Convert Sale_Date to date and set invalid values to null.", "set_null"),
        ("Convert Sale_Date to date. Set unparseable Sale_Date values to null.", "set_null"),
        (
            "Convert Sale_Date to date. Fail the pipeline if any Sale_Date is invalid.",
            "fail_pipeline",
        ),
        ("Convert Sale_Date to date, rejecting rows that cannot be parsed.", "reject_row"),
    ],
)
def test_invalid_value_behaviour_is_extracted(sentence: str, on_error: str) -> None:
    found = extract(sentence, [(n, t) for n, t in COLUMNS], source="requirement")
    stated = {c.params.get("on_error") for c in found if c.kind in {"cast", "cast_on_error"}}
    assert on_error in stated, [(c.kind, c.params) for c in found]


def test_ordinary_sentences_do_not_become_prohibitions() -> None:
    text = "Remove duplicate rows by Product_ID. Trim whitespace from Sales_Rep."
    found = extract(text, [(n, t) for n, t in COLUMNS], source="requirement")
    assert not any(c.kind == "prohibited_operation" for c in found)
    assert {c.kind for c in found} >= {"dedupe", "trim"}
