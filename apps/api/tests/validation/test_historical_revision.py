"""Validator 1.3.0: historical (spec 1.0) pipelines and revision-aware requirement checks.

Found by re-validating a stored spec 1.0 sales pipeline (two versions): the legacy 5% failure
policy was shown as "no rejection limit", "Validate that A, B, C and D are not null. Fail the
pipeline if this validation fails." was not parsed, "Preserve all other values." was ambiguous,
and the revision's references to "the existing ... steps" were unverifiable. The replay uses the
stored versions' shape; the other cases use unrelated schemas to show the checks are generic."""

from __future__ import annotations

from typing import Any

import pytest

from app.compiler.analysis import snapshot_of
from app.compiler.runtime import pandas_runtime
from app.pipelines import quality
from app.pipelines.spec import PipelineSpec
from app.validation import engine, synthetic
from app.validation.extract import extract
from tests.validation.test_authorization import SALES

# ------------------------------------------------------------------------------- helpers


def spec_doc(
    columns: list[tuple[str, str]],
    steps: list[dict[str, Any]],
    *,
    version: str = "1.1",
    quality_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    q = quality_doc or (
        {"max_rejected_ratio": 0.05, "rejected_rows_output": True}
        if version == "1.0"
        else {"failure_policy": "reject_and_continue"}
    )
    return {
        "spec_version": version,
        "metadata": {"name": "plan", "source_requirement": "r", "generated_by": "llm"},
        "source": {"type": "csv", "dataset_id": "00000000-0000-4000-8000-000000000001"},
        "schema": {"columns": [{"name": n, "type": t, "nullable": True} for n, t in columns]},
        "steps": steps,
        "output": {"type": "managed_dataset", "dataset_name": "cleaned_sales_data"},
        "quality": q,
    }


def validate(
    doc: dict[str, Any],
    requirement: str,
    *,
    instructions: list[str] | None = None,
    revision: str | None = None,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = PipelineSpec.model_validate(doc)
    data = engine.ValidationInput(
        spec=spec,
        spec_hash_ok=True,
        version=2 if baseline else 1,
        version_status="valid",
        requires_review=False,
        requirement=requirement,
        instructions=instructions or [],
        clarification=[],
        planning={},
        policy_notes=[],
        dataset_snapshot={"kind": "dataset", "row_count": 1000, "columns": []},
        baseline_spec=baseline,
        snapshot=snapshot_of(spec),
        revision_instruction=revision,
    )
    prepared = engine.prepare(data, run_synthetic=False)
    prepared.runs = [synthetic.TargetRun("pandas", "passed")]
    return engine.finish(prepared, None)


def items(report: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [i for i in report["requirements"] if i["constraint"]["kind"] == kind]


def codes(report: dict[str, Any]) -> set[str]:
    return {i["code"] for i in report["issues"] if i["severity"] in {"blocking", "review"}}


SALES_NAMES = [n for n, _ in SALES]
KEPT = [n for n in SALES_NAMES if n != "Region_and_Sales_Rep"]
REQUIRED = ["Product_ID", "Sale_Date", "Quantity_Sold", "Sales_Amount"]
DEDUPE_V1 = {
    "id": "remove_exact_duplicates",
    "op": "remove_duplicates",
    "params": {"keep": "first", "subset": SALES_NAMES},
}
DEDUPE_V2 = {
    "id": "remove_exact_duplicates",
    "op": "remove_duplicates",
    "params": {"keep": "first", "subset": None},
}
NOT_NULL = {
    "id": "validate_required_columns_not_null",
    "op": "validate_not_null",
    "params": {"columns": REQUIRED, "on_failure": "fail_pipeline"},
}
SELECT = {"id": "select_final_columns", "op": "select_columns", "params": {"columns": KEPT}}
REQUIREMENT = (
    "Prepare the sales dataset for sales and revenue analysis. 1. Remove exact duplicate rows "
    "using all original columns. 2. Validate that Product_ID, Sale_Date, Quantity_Sold and "
    "Sales_Amount are not null. Fail the pipeline if this validation fails. 3. Remove "
    "Region_and_Sales_Rep by retaining the other 13 existing columns. 4. Define a CSV output "
    "named cleaned_sales_data. Preserve all other values. Do not invent columns, impute missing "
    "values, perform aggregations or introduce additional transformations."
)
REVISION = (
    "Preserve the existing deduplication and non-null validation steps exactly. Add a third "
    "transformation using select_columns to retain exactly these 13 columns: "
    + ", ".join(KEPT)
    + ". Exclude Region_and_Sales_Rep. Place select_columns after deduplication and non-null "
    "validation. Do not introduce, remove or modify any other transformations."
)
V1 = spec_doc(SALES, [DEDUPE_V1, NOT_NULL], version="1.0")
V2 = spec_doc(SALES, [DEDUPE_V2, NOT_NULL, SELECT], version="1.0")


# ------------------------------------------------------------------- 6. historical replay


def test_historical_sales_revision_is_ready_with_every_rule_checked() -> None:
    report = validate(V2, REQUIREMENT, instructions=[REVISION], revision=REVISION, baseline=V1)
    assert report["outcome"] == "ready_for_approval", report["issues"]
    assert report["summary"]["review"] == 0
    assert all(i["status"] == "satisfied" for i in report["requirements"])
    not_null = items(report, "not_null")
    assert sorted(c["constraint"]["columns"][0] for c in not_null) == sorted(REQUIRED)
    assert {c["constraint"]["params"]["action"] for c in not_null} == {"fail"}
    preserved = items(report, "preserve_values")
    assert sorted(c["constraint"]["columns"][0] for c in preserved) == sorted(KEPT)
    steps = items(report, "preserve_steps")
    assert len(steps) == 2  # the named steps, and "no other transformation"
    assert items(report, "step_order")[0]["status"] == "satisfied"
    assert report["impact"]["failure_policy"]["rejection_limit"] == 50
    assert report["impact"]["failure_policy"]["triggered_at"] == 51


def test_first_historical_version_still_fails_on_the_unremoved_column() -> None:
    report = validate(V1, REQUIREMENT)
    assert report["outcome"] == "validation_failed"
    assert "missing_transformation" in codes(report)
    assert not {"not_parsed", "untraced_destructive_step", "ambiguous_reference"} & codes(report)


def test_historical_spec_document_and_hash_are_untouched() -> None:
    spec = PipelineSpec.model_validate(V2)
    before = spec.content_hash()
    validate(V2, REQUIREMENT, instructions=[REVISION], revision=REVISION, baseline=V1)
    assert spec.spec_version == "1.0"
    assert PipelineSpec.model_validate(V2).content_hash() == before


# --------------------------------------------------------- 1. historical failure policy


def test_legacy_ratio_summary_shows_threshold_limit_and_trigger() -> None:
    q = PipelineSpec.model_validate(V2).quality
    s = quality.summary(q, 1000)
    assert s["mode"] == quality.LEGACY_MODE
    assert (s["threshold_basis_points"], s["rejection_limit"], s["triggered_at"]) == (500, 50, 51)
    assert s["threshold_ratio"] == 0.05
    unknown = quality.summary(q, None)
    assert unknown["threshold_basis_points"] == 500
    assert unknown["rejection_limit"] is None


@pytest.mark.parametrize("rows", [1, 7, 99, 100, 999, 1000, 1001, 12_345])
@pytest.mark.parametrize("ratio", [0.0, 0.01, 0.05, 0.07, 0.1, 0.29, 0.3333, 0.5, 1.0])
def test_legacy_limit_matches_the_runtime_comparison(rows: int, ratio: float) -> None:
    """The summary mirrors the runtime that enforces spec 1.0 (rejected / rows > ratio)."""
    limit = quality.legacy_rejection_limit(rows, ratio)

    def fails(rejected: int) -> bool:
        try:
            pandas_runtime.check_quality(rows, [0] * rejected, ratio)  # type: ignore[arg-type]
        except pandas_runtime.PipelineFailure:
            return True
        return False

    assert not fails(limit)
    if limit < rows:
        assert fails(limit + 1)


def test_runtime_enforces_the_historical_five_percent() -> None:
    policy = quality.effective(PipelineSpec.model_validate(V2).quality).runtime_literal()
    assert policy == {"mode": "legacy_max_ratio", "max_ratio": 0.05}
    pandas_runtime.check_quality(1000, [0] * 50, policy["max_ratio"])  # type: ignore[arg-type]
    with pytest.raises(pandas_runtime.PipelineFailure):
        pandas_runtime.check_quality(1000, [0] * 51, policy["max_ratio"])  # type: ignore[arg-type]


def test_new_reject_and_continue_policies_get_no_limit() -> None:
    q = PipelineSpec.model_validate(spec_doc(SALES, [NOT_NULL])).quality
    s = quality.summary(q, 1000)
    assert (s["mode"], s["threshold_basis_points"], s["rejection_limit"]) == (
        "reject_and_continue",
        None,
        None,
    )
    assert "threshold_ratio" not in s


# --------------------------------------------------------------- 2. not-null extraction

ORDERS = [("order_id", "string"), ("amount", "decimal"), ("placed_at", "date"), ("note", "string")]


@pytest.mark.parametrize(
    ("text", "action"),
    [
        (
            "Validate that order_id and amount are not null. Fail the pipeline if this "
            "validation fails.",
            "fail",
        ),
        ("Ensure order_id and amount are populated; otherwise fail the run.", "fail"),
        (
            "Check that order_id and amount are non-null and stop the job if any of them is "
            "missing.",
            "fail",
        ),
        ("Verify that order_id and amount have no missing values.", "reject"),
        ("Make sure order_id and amount are not empty.", "reject"),
    ],
)
def test_imperative_not_null_checks_are_extracted(text: str, action: str) -> None:
    found = [c for c in extract(text, ORDERS, source="requirement") if c.kind != "unparsed"]
    assert [(c.kind, c.columns, c.params["action"]) for c in found] == [
        ("not_null", ["order_id"], action),
        ("not_null", ["amount"], action),
    ]
    assert not any(c.kind == "unparsed" for c in extract(text, ORDERS, source="requirement"))


def test_a_percentage_failure_is_a_policy_not_a_not_null_failure() -> None:
    text = (
        "Validate that order_id is not null. Fail the pipeline if more than 5% of rows are "
        "rejected."
    )
    found = extract(text, ORDERS, source="requirement")
    assert [c.params.get("action") for c in found if c.kind == "not_null"] == ["reject"]
    assert any(c.kind == "failure_policy" for c in found)


def test_reject_row_does_not_satisfy_a_required_pipeline_failure() -> None:
    requirement = (
        "Validate that order_id and amount are not null. Fail the pipeline if this "
        "validation fails."
    )
    step = {"id": "nn", "op": "validate_not_null", "params": {"columns": ["order_id", "amount"]}}
    rejecting = validate(
        spec_doc(ORDERS, [{**step, "params": {**step["params"], "on_failure": "reject_row"}}]),
        requirement,
    )
    assert rejecting["outcome"] == "validation_failed"
    assert "incorrect_failure_behaviour" in codes(rejecting)
    failing = validate(
        spec_doc(ORDERS, [{**step, "params": {**step["params"], "on_failure": "fail_pipeline"}}]),
        requirement,
    )
    assert failing["outcome"] == "ready_for_approval", failing["issues"]
    assert "untraced_destructive_step" not in codes(failing)


# --------------------------------------------------------------- 3. remaining values


def test_other_values_resolve_to_the_columns_not_explicitly_changed() -> None:
    requirement = "Convert placed_at to date. Remove note. Preserve all other values."
    steps = [
        {
            "id": "keep",
            "op": "select_columns",
            "params": {"columns": ["order_id", "amount", "placed_at"]},
        }
    ]
    report = validate(
        spec_doc(
            [*ORDERS[:2], ("placed_at", "string"), ORDERS[3]],
            [
                {
                    "id": "c",
                    "op": "cast_types",
                    "params": {"casts": {"placed_at": "date"}, "on_error": "reject_row"},
                },
                *steps,
            ],
        ),
        requirement,
    )
    preserved = items(report, "preserve_values")
    assert sorted(i["constraint"]["columns"][0] for i in preserved) == ["amount", "order_id"]
    assert all(i["status"] == "satisfied" for i in preserved)
    assert "ambiguous_reference" not in codes(report)


def test_preserving_other_values_never_permits_an_extra_change() -> None:
    requirement = "Remove note. Preserve all other values."
    steps = [
        {"id": "c", "op": "cast_types", "params": {"casts": {"amount": "integer"}}},
        {
            "id": "keep",
            "op": "select_columns",
            "params": {"columns": ["order_id", "amount", "placed_at"]},
        },
    ]
    report = validate(spec_doc(ORDERS, steps), requirement)
    amount = [
        i for i in items(report, "preserve_values") if i["constraint"]["columns"] == ["amount"]
    ]
    assert amount[0]["status"] == "violated"
    assert report["outcome"] == "validation_failed"


def test_an_unrequested_column_removal_violates_other_values() -> None:
    requirement = "Remove note. Preserve all other values."
    steps = [{"id": "keep", "op": "select_columns", "params": {"columns": ["order_id", "amount"]}}]
    report = validate(spec_doc(ORDERS, steps), requirement)
    placed = [
        i for i in items(report, "preserve_values") if i["constraint"]["columns"] == ["placed_at"]
    ]
    assert placed[0]["status"] == "violated"


def test_other_values_stay_ambiguous_when_a_change_names_no_column() -> None:
    requirement = "Convert the dates to date. Preserve all other values."
    keep_all = {"id": "k", "op": "select_columns", "params": {"columns": [n for n, _ in ORDERS]}}
    report = validate(spec_doc(ORDERS, [keep_all]), requirement)
    remaining = items(report, "preserve_values")
    assert remaining
    assert all(not i["constraint"]["columns"] for i in remaining)
    assert remaining[0]["status"] == "ambiguous"
    assert report["outcome"] != "ready_for_approval"


# ------------------------------------------------------------- 4. revision references

BASE_STEPS = [
    {"id": "d", "op": "remove_duplicates", "params": {"subset": None}},
    {
        "id": "n",
        "op": "validate_not_null",
        "params": {"columns": ["order_id"], "on_failure": "fail_pipeline"},
    },
]
KEEP_SAME = "Keep the existing deduplication and null checks unchanged."


def test_unchanged_referenced_steps_satisfy_the_revision() -> None:
    base = spec_doc(ORDERS, BASE_STEPS)
    report = validate(
        base, "Clean orders.", instructions=[KEEP_SAME], revision=KEEP_SAME, baseline=base
    )
    assert items(report, "preserve_steps")[0]["status"] == "satisfied"


@pytest.mark.parametrize(
    "changed",
    [
        {"on_failure": "reject_row"},  # failure behaviour
        {"columns": ["order_id", "amount"]},  # columns
    ],
)
def test_a_changed_referenced_step_is_flagged(changed: dict[str, Any]) -> None:
    base = spec_doc(ORDERS, BASE_STEPS)
    now = spec_doc(
        ORDERS, [BASE_STEPS[0], {**BASE_STEPS[1], "params": {**BASE_STEPS[1]["params"], **changed}}]
    )
    report = validate(
        now, "Clean orders.", instructions=[KEEP_SAME], revision=KEEP_SAME, baseline=base
    )
    item = items(report, "preserve_steps")[0]
    assert item["status"] == "violated"
    assert item["code"] == "preserved_step_changed"
    assert report["outcome"] == "validation_failed"


def test_reordered_referenced_steps_are_flagged() -> None:
    base = spec_doc(ORDERS, BASE_STEPS)
    now = spec_doc(ORDERS, list(reversed(BASE_STEPS)))
    report = validate(
        now, "Clean orders.", instructions=[KEEP_SAME], revision=KEEP_SAME, baseline=base
    )
    assert items(report, "preserve_steps")[0]["status"] == "violated"


def test_no_other_transformation_flags_an_unrequested_addition() -> None:
    base = spec_doc(ORDERS, BASE_STEPS)
    text = "Add a trim step on note. Do not introduce, remove or modify any other transformations."
    trim = {"id": "t", "op": "trim_whitespace", "params": {"columns": ["note"]}}
    cast = {"id": "c", "op": "cast_types", "params": {"casts": {"amount": "float"}}}
    ok = validate(
        spec_doc(ORDERS, [*BASE_STEPS, trim]),
        "Clean orders.",
        instructions=[text],
        revision=text,
        baseline=base,
    )
    assert [i["status"] for i in items(ok, "preserve_steps")] == ["satisfied"]
    extra = validate(
        spec_doc(ORDERS, [*BASE_STEPS, trim, cast]),
        "Clean orders.",
        instructions=[text],
        revision=text,
        baseline=base,
    )
    assert [i["status"] for i in items(extra, "preserve_steps")] == ["violated"]


def test_references_need_an_earlier_version_and_stay_under_review_without_one() -> None:
    base = spec_doc(ORDERS, BASE_STEPS)
    report = validate(base, "Clean orders.", instructions=[KEEP_SAME], revision=KEEP_SAME)
    item = items(report, "preserve_steps")[0]
    assert item["status"] == "not_verifiable"
    assert report["outcome"] == "review_required"


def test_an_older_revision_instruction_does_not_constrain_later_versions() -> None:
    base = spec_doc(ORDERS, BASE_STEPS)
    now = spec_doc(ORDERS, [BASE_STEPS[0]])
    later = "Remove the null check."
    report = validate(
        now, "Clean orders.", instructions=[KEEP_SAME, later], revision=later, baseline=base
    )
    assert items(report, "preserve_steps") == []
