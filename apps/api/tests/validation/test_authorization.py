"""M5 refinement: value/record preservation, unauthorized consequential steps, rules invalidated
by later steps, policy phrasing coverage, and the planner's authorization guard.

The first cases replay the plan observed in manual verification (sales_data); the synthetic
cases use unrelated schemas to show the checks are generic."""

from __future__ import annotations

from typing import Any

from app.compiler.analysis import snapshot_of
from app.pipelines import authorization, clarify
from app.pipelines.spec import PipelineSpec
from app.pipelines.validation import DatasetSnapshot
from app.validation import engine, synthetic
from app.validation.extract import extract

SALES = [
    ("Product_ID", "integer"),
    ("Sale_Date", "string"),
    ("Sales_Rep", "string"),
    ("Region", "string"),
    ("Sales_Amount", "float"),
    ("Quantity_Sold", "integer"),
    ("Product_Category", "string"),
    ("Unit_Cost", "float"),
    ("Unit_Price", "float"),
    ("Customer_Type", "string"),
    ("Discount", "float"),
    ("Payment_Method", "string"),
    ("Sales_Channel", "string"),
    ("Region_and_Sales_Rep", "string"),
]
REQUIREMENT = (
    "Prepare this dataset for sales and revenue analysis. Identify redundant information, improve "
    "data types where appropriate, and enforce the provided sales data governance policies. "
    "Preserve all valid records and financial values."
)
POLICY = {
    "title": "Sales Data Governance Policy",
    "text": "1. Product_ID, Sale_Date and Sales_Amount must not contain null values.\n"
    "2. Discount must be between 0 and 1, inclusive.\n"
    "3. Quantity_Sold must be greater than or equal to zero.\n"
    "4. Invalid records must be rejected without failing the entire pipeline.\n"
    "5. Product_ID, Region, Sales_Rep and Sales_Amount must be retained in the final dataset.\n"
    "6. All financial values must be preserved without unauthorized modification.",
}
POLICY_STEPS: list[dict[str, Any]] = [
    {
        "id": "validate_not_null_keys",
        "op": "validate_not_null",
        "params": {"columns": ["Product_ID", "Sale_Date", "Sales_Amount"]},
    },
    {
        "id": "validate_discount_range",
        "op": "validate_range",
        "params": {"column": "Discount", "min": 0, "max": 1},
    },
    {
        "id": "validate_quantity_non_negative",
        "op": "validate_range",
        "params": {"column": "Quantity_Sold", "min": 0},
    },
]
OBSERVED_EXTRA: list[dict[str, Any]] = [
    {
        "id": "cast_financials_to_decimal",
        "op": "cast_types",
        "params": {
            "casts": {
                "Discount": "decimal",
                "Unit_Cost": "decimal",
                "Unit_Price": "decimal",
                "Sales_Amount": "decimal",
            },
            "on_error": "set_null",
        },
    },
    {
        "id": "validate_financial_integrity",
        "op": "validate_not_null",
        "params": {"columns": ["Sales_Amount", "Unit_Cost", "Unit_Price"]},
    },
]


def make_spec(
    columns: list[tuple[str, str]],
    steps: list[dict[str, Any]],
    *,
    policy: str = "reject_and_continue",
    citations: list[dict[str, Any]] | None = None,
) -> PipelineSpec:
    return PipelineSpec.model_validate(
        {
            "spec_version": "1.1",
            "metadata": {"name": "plan", "source_requirement": "r", "generated_by": "llm"},
            "source": {"type": "csv", "dataset_id": "00000000-0000-4000-8000-000000000001"},
            "schema": {"columns": [{"name": n, "type": t, "nullable": True} for n, t in columns]},
            "steps": steps,
            "output": {"type": "managed_dataset", "dataset_name": "out"},
            "quality": {"failure_policy": policy},
            "policy_references": citations or [],
        }
    )


def run(
    s: PipelineSpec,
    requirement: str,
    notes: list[dict[str, Any]] | None = None,
    planning: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = engine.ValidationInput(
        spec=s,
        spec_hash_ok=True,
        version=1,
        version_status="valid",
        requires_review=False,
        requirement=requirement,
        instructions=[],
        clarification=[],
        planning=planning or {},
        policy_notes=notes or [],
        dataset_snapshot={"kind": "dataset", "row_count": 1000, "columns": []},
        baseline_spec=None,
        snapshot=snapshot_of(s),
    )
    prepared = engine.prepare(data, run_synthetic=False)
    prepared.runs = [synthetic.TargetRun("pandas", "passed")]
    return engine.finish(prepared, None)


def issues(report: dict[str, Any], severity: str | None = None) -> set[str]:
    return {i["code"] for i in report["issues"] if severity is None or i["severity"] == severity}


def policy_status(report: dict[str, Any]) -> dict[tuple[str, tuple[str, ...]], str]:
    return {
        (p["constraint"]["kind"], tuple(p["constraint"]["columns"])): p["status"]
        for p in report["policies"]
    }


# ----------------------------------------------------------------------- extraction


def test_every_sales_policy_statement_is_extracted() -> None:
    found = {
        (c.kind, tuple(c.columns), c.modality)
        for c in extract(
            f"{POLICY['title']}. {POLICY['text']}",
            SALES,
            source="policy",
            source_ref="P1",
            policy=True,
        )
    }
    for col in ("Product_ID", "Sale_Date", "Sales_Amount"):
        assert ("not_null", (col,), "mandatory") in found
    assert ("range", ("Discount",), "mandatory") in found
    assert ("range", ("Quantity_Sold",), "mandatory") in found
    assert ("failure_policy", (), "mandatory") in found
    for col in ("Product_ID", "Region", "Sales_Rep", "Sales_Amount"):
        assert ("keep_column", (col,), "mandatory") in found
    for col in ("Sales_Amount", "Unit_Cost", "Unit_Price", "Discount"):
        assert ("preserve_values", (col,), "mandatory") in found
    assert not any(kind == "unparsed" for kind, _, _ in found)


def test_requirement_preservation_phrases_are_extracted() -> None:
    kinds = {
        (c.kind, c.params.get("scope")) for c in extract(REQUIREMENT, SALES, source="requirement")
    }
    assert ("preserve_rows", "valid") in kinds
    assert ("preserve_values", None) in kinds


def test_column_lists_before_a_modal_are_followed_back_only_over_bare_names() -> None:
    cols = [("a_id", "string"), ("name", "string"), ("email", "string")]
    got = extract("Trim name, a_id must not be empty.", cols, source="requirement")
    assert {tuple(c.columns) for c in got if c.kind == "not_null"} == {("a_id",)}


def test_unnamed_values_to_preserve_are_reported_as_ambiguous() -> None:
    cols = [("code", "string"), ("label", "string")]
    got = extract("All financial values must be preserved.", cols, source="policy", policy=True)
    assert [c.kind for c in got] == ["preserve_values"]
    assert got[0].columns == []
    assert got[0].ambiguity


# ----------------------------------------------------------------------- engine


def test_observed_sales_plan_fails_advanced_validation_with_specific_reasons() -> None:
    report = run(make_spec(SALES, POLICY_STEPS + OBSERVED_EXTRA), REQUIREMENT, [POLICY])
    assert report["outcome"] == "validation_failed"
    assert report["checks"]["structurally_valid"] is True
    assert report["checks"]["policy_checks_passed"] is False
    blocking = issues(report, "blocking")
    assert {"unauthorized_value_change", "unauthorized_row_rejection", "no_executable_target"} <= (
        blocking | issues(report, "blocking")
    )
    status = policy_status(report)
    assert status[("preserve_values", ("Sales_Amount",))] == "violated"
    # The later set_null cast is re-checked by validate_financial_integrity for Sales_Amount;
    # Discount's range check runs before its conversion and is no longer final.
    assert status[("not_null", ("Sales_Amount",))] == "satisfied"
    assert status[("range", ("Discount",))] == "partially_satisfied"
    rows = next(i for i in report["issues"] if i["code"] == "unauthorized_row_rejection")
    assert "Unit_Cost, Unit_Price" in rows["message"]
    target = next(i for i in report["issues"] if i["code"] == "no_executable_target")
    assert "float to decimal" in target["message"]
    assert report["targets"]["pandas"]["compatible"] is False


def test_policy_only_sales_plan_needs_review_only_for_the_inferred_scope() -> None:
    report = run(make_spec(SALES, POLICY_STEPS), REQUIREMENT, [POLICY])
    assert report["outcome"] == "review_required"
    assert issues(report, "blocking") == set()
    assert issues(report, "review") == {"preservation_scope_inferred"}
    assert all(p["status"] == "satisfied" for p in report["policies"]), report["policies"]
    assert all(r["status"] == "satisfied" for r in report["requirements"])


def test_null_check_invalidated_by_a_later_set_null_cast() -> None:
    cols = [("id", "string"), ("price", "string")]
    steps = [
        {"id": "nn", "op": "validate_not_null", "params": {"columns": ["price"]}},
        {
            "id": "to_num",
            "op": "cast_types",
            "params": {"casts": {"price": "decimal"}, "on_error": "set_null"},
        },
    ]
    report = run(
        make_spec(cols, steps),
        "Convert price to decimal.",
        [{"title": "Rules", "text": "price must not be null."}],
    )
    item = next(p for p in report["policies"] if p["constraint"]["kind"] == "not_null")
    assert item["status"] == "violated"
    assert item["code"] == "invalidated_by_later_step"
    assert report["outcome"] == "validation_failed"


def test_strict_policy_violates_reject_without_failing() -> None:
    cols = [("id", "string"), ("qty", "integer")]
    steps = [{"id": "q", "op": "validate_range", "params": {"column": "qty", "min": 0}}]
    note = {
        "title": "Ops",
        "text": "qty must be at least 0. Invalid records must be rejected without failing the run.",
    }
    strict = run(make_spec(cols, steps, policy="strict"), "Reject rows with negative qty.", [note])
    assert "incorrect_failure_policy" in {i["code"] for i in strict["issues"]} or any(
        p["code"] == "incorrect_failure_policy" for p in strict["policies"]
    )
    assert strict["outcome"] == "validation_failed"
    ok = run(make_spec(cols, steps), "Reject rows with negative qty.", [note])
    assert ok["outcome"] == "ready_for_approval", ok["issues"]


def test_payroll_unrequested_rounding_and_fill_violate_preservation() -> None:
    cols = [("employee", "string"), ("salary", "decimal"), ("bonus", "decimal")]
    steps = [
        {"id": "round", "op": "cast_types", "params": {"casts": {"salary": "integer"}}},
        {
            "id": "fill",
            "op": "handle_missing",
            "params": {"columns": ["bonus"], "strategy": "fill_constant", "value": 0},
        },
    ]
    report = run(make_spec(cols, steps), "Keep salary and bonus values unchanged.")
    assert report["outcome"] == "validation_failed"
    msgs = [i["message"] for i in report["issues"] if i["code"] == "unauthorized_value_change"]
    assert any("salary" in m and "lossy" in m for m in msgs)
    assert any("bonus" in m and "fills" in m for m in msgs)


def test_explicitly_requested_change_to_preserved_values_needs_review_not_failure() -> None:
    cols = [("sku", "string"), ("price", "string")]
    steps = [{"id": "c", "op": "cast_types", "params": {"casts": {"price": "decimal"}}}]
    report = run(
        make_spec(cols, steps),
        "Convert price to decimal and reject rows that cannot be converted.",
        [{"title": "Pricing", "text": "price values must remain unchanged."}],
    )
    item = next(p for p in report["policies"] if p["constraint"]["kind"] == "preserve_values")
    assert item["status"] == "partially_satisfied"
    assert item["code"] == "preservation_conflict"
    assert report["outcome"] == "review_required"


def test_untraced_type_change_without_any_preservation_rule_needs_review() -> None:
    cols = [("id", "string"), ("score", "float")]
    steps = [
        {"id": "trim", "op": "trim_whitespace", "params": {"columns": ["id"]}},
        {"id": "c", "op": "cast_types", "params": {"casts": {"score": "integer"}}},
    ]
    report = run(make_spec(cols, steps), "Trim id.")
    assert "untraced_value_change" in issues(report, "review")
    assert report["outcome"] == "review_required"


def test_accepted_decision_authorizes_its_row_rejection() -> None:
    cols = [("id", "string"), ("qty", "integer")]
    steps = [
        {
            "id": "rec_non_negative_qty",
            "op": "validate_range",
            "params": {"column": "qty", "min": 0},
        }
    ]
    planning = {"directives": {"accepted_steps": ["rec_non_negative_qty"]}}
    report = run(make_spec(cols, steps), "Preserve all valid records.", planning=planning)
    rows = next(r for r in report["requirements"] if r["constraint"]["kind"] == "preserve_rows")
    assert rows["status"] == "satisfied"
    unaccepted = run(make_spec(cols, steps), "Preserve all valid records.")
    rows = next(r for r in unaccepted["requirements"] if r["constraint"]["kind"] == "preserve_rows")
    assert rows["status"] == "violated"
    assert unaccepted["outcome"] == "validation_failed"


# ----------------------------------------------------------------------- planner guard


def snapshot(columns: list[tuple[str, str]]) -> DatasetSnapshot:
    return snapshot_of(
        make_spec(
            columns, [{"id": "t", "op": "trim_whitespace", "params": {"columns": [columns[0][0]]}}]
        )
    )


def steps_of(doc: list[dict[str, Any]]) -> list[Any]:
    return list(make_spec(SALES, doc).steps)


def test_guard_withholds_the_observed_unrequested_financial_changes() -> None:
    allowed = authorization.scope(
        [REQUIREMENT, f"{POLICY['title']}. {POLICY['text']}"], snapshot(SALES)
    )
    kept, findings = authorization.withhold(
        steps_of(POLICY_STEPS + OBSERVED_EXTRA), snapshot(SALES), allowed
    )
    ids = [s.id for s in kept]
    assert "cast_financials_to_decimal" not in ids
    integrity = next(s for s in kept if s.id == "validate_financial_integrity")
    assert integrity.params.columns == ["Sales_Amount"]  # policy-backed column only
    assert [s.id for s in kept[:3]] == [s["id"] for s in POLICY_STEPS]
    assert {f.code for f in findings} == {"unrequested_step_withheld"}
    assert any("Unit_Cost, Unit_Price" in f.message for f in findings)


def test_guard_keeps_explicit_and_needed_conversions() -> None:
    cols = [("order_date", "string"), ("amount", "string"), ("note", "string")]
    doc = [
        {
            "id": "c",
            "op": "cast_types",
            "params": {"casts": {"order_date": "date", "amount": "decimal"}},
        },
        {
            "id": "f",
            "op": "filter_rows",
            "params": {
                "conditions": [{"column": "order_date", "operator": "gte", "value": "2024-01-01"}]
            },
        },
    ]
    snap = snapshot(cols)
    steps = list(make_spec(cols, doc).steps)
    allowed = authorization.scope(["Only keep orders placed on or after 2024-01-01."], snap)
    kept, findings = authorization.withhold(steps, snap, allowed)
    assert kept[0].params.casts == {"order_date": "date"}  # needed by the requested filter
    assert any("amount" in f.message for f in findings)
    allowed = authorization.scope(
        ["Only keep orders placed on or after 2024-01-01. Convert amount to decimal."], snap
    )
    kept, findings = authorization.withhold(steps, snap, allowed)
    assert kept[0].params.casts == {"order_date": "date", "amount": "decimal"}
    assert not findings


def test_guard_never_touches_protected_steps() -> None:
    steps = steps_of(OBSERVED_EXTRA)
    allowed = authorization.scope([], snapshot(SALES), protected={s.id for s in steps})
    kept, findings = authorization.withhold(steps, snapshot(SALES), allowed)
    assert kept == steps
    assert not findings


# ----------------------------------------------------------------------- recommendations


def test_broad_improvement_language_is_detected_in_mixed_requirements() -> None:
    assert clarify.broad_improvement(REQUIREMENT)
    assert not clarify.broad_improvement("Reject rows with negative amount.")


def test_policy_mandated_operations_are_not_offered_as_optional() -> None:
    stated = clarify.stated_operations(
        [(REQUIREMENT, False), (f"{POLICY['title']}. {POLICY['text']}", True)], snapshot(SALES)
    )
    assert ("validate_range", "Discount") in stated
    assert ("cast_types", "Sale_Date") not in stated  # still a recommendation question


def test_plural_column_words_match_in_guard_and_extraction() -> None:
    cols = [("sku", "string"), ("quantity", "integer"), ("salary", "decimal")]
    text = "Quantities must never be negative and salaries must be at least 0."
    allowed = authorization.scope([text], snapshot(cols))
    assert {"quantity", "salary"} <= allowed.rows
    got = {tuple(c.columns) for c in extract(text, cols, source="requirement") if c.kind == "range"}
    assert got == {("quantity",), ("salary",)}


def test_filter_on_values_the_text_states_is_kept_without_a_column_name() -> None:
    cols = [("order_id", "string"), ("country", "string"), ("channel", "string")]
    doc = [
        {
            "id": "eu",
            "op": "filter_rows",
            "params": {
                "conditions": [{"column": "country", "operator": "in", "value": ["DE", "FR"]}]
            },
        },
        {
            "id": "web",
            "op": "filter_rows",
            "params": {"conditions": [{"column": "channel", "operator": "eq", "value": "web"}]},
        },
    ]
    snap = snapshot(cols)
    allowed = authorization.scope(["Only keep EU orders (DE, FR)."], snap)
    kept, findings = authorization.withhold(list(make_spec(cols, doc).steps), snap, allowed)
    assert [s.id for s in kept] == ["eu"]
    assert len(findings) == 1


def test_rejected_decision_summary_is_not_a_requirement() -> None:
    """The validator reads clarification answers as requirement text, but a rejected
    recommendation is only a rejected_operation directive (M6 live run, Scenario A)."""
    from app.services.validation import clarification_texts

    assumptions = [
        "Your choice: Accepted: Cast to date, reject unparseable rows "
        "(Convert Sale_Date to a date).",
        "Your choice: Rejected: Enforce Discount between 0 and 1 (kept as is).",
        "Your instruction: keep Discount as provided.",
        "No database connections are registered.",
    ]
    texts = clarification_texts(assumptions)
    assert texts == [
        "Accepted: Cast to date, reject unparseable rows (Convert Sale_Date to a date).",
        "keep Discount as provided.",
    ]
    cols = [(n, t) for n, t in SALES]
    rejected = extract(
        "Rejected: Enforce Discount between 0 and 1 (kept as is).", cols, source="clarification"
    )
    assert any(c.kind == "range" for c in rejected)  # why the text must never reach extraction
    assert not any(
        c.kind == "range" for t in texts for c in extract(t, cols, source="clarification")
    )
    assert clarify.is_decision_summary("Rejected: Enforce Discount between 0 and 1 (kept as is).")
    assert not clarify.is_decision_summary("Drop rows with missing values in Region.")
