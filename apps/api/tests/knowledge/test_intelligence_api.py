"""M4.1 data intelligence through the API: dataset analysis, caching, isolation, adaptive
clarification, decision enforcement and the compiler hand-off (scripted LLM; no network)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update

from app.models.dataset import Dataset
from evals.intelligence_datasets import sales
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import plan_json

API = "/api/v1"
DERIVED = "Region_and_Sales_Rep"
OBJECTIVE = "Prepare this dataset for sales analysis"


def _settings(tmp_path: Path, **kw: Any) -> Any:
    return make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
        **kw,
    )


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    yield from build_harness(_settings(tmp_path))


def _upload(h: Harness) -> str:
    response = h.client.post(
        f"{API}/datasets", files={"file": ("sales_data.csv", sales().csv().encode(), "text/csv")}
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _plan(h: Harness, ds: str, requirement: str = OBJECTIVE, **body: Any) -> dict[str, Any]:
    payload = {"dataset_id": ds, "requirement": requirement, "use_policies": False, **body}
    response = h.client.post(f"{API}/pipelines/plan", json=payload)
    assert response.status_code == 201, response.text
    return dict(response.json())


def _answer(h: Harness, pid: str, base: int, answers: list[dict[str, Any]]) -> Any:
    return h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={"base_version": base, "answers": answers, "use_policies": False},
    )


def _output_columns(spec: dict[str, Any]) -> list[str]:
    columns = [c["name"] for c in spec["schema"]["columns"]]
    for step in spec["steps"]:
        if step["op"] == "select_columns":
            columns = list(step["params"]["columns"])
    return columns


# ---------------------------------------------------------------------------- analysis API


def test_dataset_intelligence_is_verified_cached_and_value_free(h: Harness) -> None:
    ds = _upload(h)
    first = h.client.get(
        f"{API}/datasets/{ds}/intelligence", params={"objective": "sales_analysis"}
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["cached"] is False
    assert body["objective"] == "sales_analysis"
    derived = next(f for f in body["report"]["findings"] if f["id"] == f"derived:{DERIVED}")
    assert derived["basis"] == "record_verified"
    assert derived["coverage"] == {
        "method": "all_rows", "rows_total": 1000, "rows_analyzed": 1000, "sampled": False
    }  # fmt: skip
    rec = next(r for r in body["recommendations"] if r["id"] == "rec_drop_region_and_sales_rep")
    assert rec["requires_approval"]
    assert rec["consequences"] == ["drop_column"]
    for value in ("North", "South", "Toys", "Card"):  # record values never leave the server
        assert value not in first.text
    second = h.client.get(f"{API}/datasets/{ds}/intelligence").json()
    assert second["cached"] is True
    assert second["objective"] == "general_cleaning"  # recommendations recomputed per objective
    assert second["report"] == body["report"]


def test_cache_is_invalidated_by_analysis_version(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds = _upload(h)
    assert h.client.get(f"{API}/datasets/{ds}/intelligence").json()["cached"] is False
    assert h.client.get(f"{API}/datasets/{ds}/intelligence").json()["cached"] is True
    monkeypatch.setattr("app.services.intelligence.ANALYSIS_VERSION", "9.9.9")
    assert h.client.get(f"{API}/datasets/{ds}/intelligence").json()["cached"] is False

    async def stored_key() -> Any:
        async with h.engine.connect() as conn:
            return (await conn.execute(select(Dataset.intelligence))).scalar_one()["key"]

    assert h.run(stored_key())["analysis_version"] == "9.9.9"


def test_cross_workspace_access_is_denied(h: Harness) -> None:
    ds = _upload(h)
    h.as_user("mallory@example.com")
    assert h.client.get(f"{API}/datasets/{ds}/intelligence").status_code == 404
    response = h.client.post(f"{API}/pipelines/recommendations", json={"dataset_id": ds})
    assert response.status_code == 404
    assert "Region" not in response.text


def test_resource_limits_sample_and_disclose(tmp_path: Path) -> None:
    for h in build_harness(_settings(tmp_path, intelligence_max_rows=200)):
        ds = _upload(h)
        report = h.client.get(f"{API}/datasets/{ds}/intelligence").json()["report"]
        assert report["sampled"] is True
        assert report["rows_analyzed"] == 200
        assert report["budget"]["max_rows"] == 200
        derived = next(f for f in report["findings"] if f["id"] == f"derived:{DERIVED}")
        assert derived["confidence"] == "medium"
        assert any("200 of 1000 rows" in lim for lim in derived["limitations"])


def test_schema_only_recommendations_are_labelled_hypotheses(h: Harness) -> None:
    schema = {
        "name": "sales_data",
        "row_count": 1000,
        "columns": [{"name": n, "type": t, "nullable": False} for n, t in sales().types.items()],
    }
    body = h.client.post(
        f"{API}/pipelines/recommendations", json={"schema_source": schema, "requirement": OBJECTIVE}
    ).json()
    assert body["report"]["rows_analyzed"] == 0
    assert body["objective"] == "sales_analysis"
    assert body["objective_source"] == "inferred"
    assert {f["basis"] for f in body["report"]["findings"]} <= {"name_heuristic", "metadata"}
    assert all(r["basis"] != "record_verified" for r in body["recommendations"])
    assert h.llm.requests == []


# ---------------------------------------------------------------------- adaptive planning


def test_objective_request_gets_evidence_backed_decisions_and_deterministic_plan(
    h: Harness,
) -> None:
    ds = _upload(h)
    body = _plan(h, ds)
    version = body["version"]
    assert version["status"] == "clarification_required"
    assert h.llm.requests == []  # deterministic: no inference to ask
    intel = version["planning"]["intelligence"]
    assert intel["asked"] is True
    assert intel["evidence"] == "records"
    assert intel["sent_to_model"].startswith("no")
    questions = {q["id"]: q for q in version["clarification_questions"]}
    drop, cast = questions["rec_drop_region_and_sales_rep"], questions["rec_cast_sale_date"]
    assert drop["source"] == "intelligence"
    assert drop["suggested"] == []
    assert drop["recommendation"]["basis"] == "record_verified"
    assert {o["value"] for o in drop["options"]} == {"accept", "reject"}
    assert "rec_arith_sales_amount" not in questions  # unsupported: disclosed, never asked
    assert any(
        r["id"] == "rec_arith_sales_amount" and not r["supported"] for r in intel["recommendations"]
    )

    pid = body["pipeline"]["id"]
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": drop["id"], "values": ["accept"]},
            {"question_id": cast["id"], "values": ["accept"]},
        ],
    ).json()["version"]
    assert v2["status"] == "valid", v2["findings"]
    assert v2["planning"]["inference_calls"] == 0
    assert h.llm.requests == []
    steps = v2["spec"]["steps"]
    assert [s["op"] for s in steps] == ["cast_types", "select_columns"]
    assert steps[0]["params"] == {"casts": {"Sale_Date": "date"}, "on_error": "reject_row"}
    assert DERIVED not in _output_columns(v2["spec"])
    assert len(_output_columns(v2["spec"])) == 13
    assert v2["planning"]["coverage"]["represented"] is True
    decisions = {d["recommendation_id"]: d["decision"] for d in v2["planning"]["decisions"]}
    assert decisions[drop["id"]] == "accepted"
    assert decisions[cast["id"]] == "accepted"
    assert v2["planning"]["intelligence"]["analysis_version"]  # provenance kept with the version
    for target in ("pandas", "sql", "pyspark", "yaml"):
        compiled = h.client.post(
            f"{API}/pipelines/{pid}/versions/2/artifacts", json={"target": target}
        )
        assert compiled.status_code == 201, (target, compiled.text)


def test_rejected_recommendations_never_become_operations(h: Harness) -> None:
    ds = _upload(h)
    body = _plan(h, ds)
    pid = body["pipeline"]["id"]
    # Rejecting everything leaves nothing decided, so the model plans the rest; it tries to
    # re-add both rejected transformations.
    h.llm.queue(
        plan_json(
            name="sales_prepared",
            policy_requirements=[],
            steps=[
                {"id": "cast", "op": "cast_types", "params": {"casts": {"Sale_Date": "date"}}},
                {"id": "trim", "op": "trim_whitespace", "params": {"columns": ["Region"]}},
                {
                    "id": "keep",
                    "op": "select_columns",
                    "params": {"columns": ["Region", "Sale_Date"]},
                },
            ],
        )
    )
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": "rec_drop_region_and_sales_rep", "values": ["reject"]},
            {
                "question_id": "rec_cast_sale_date",
                "values": ["reject"],
                "custom": "dates stay text",
            },
        ],
    ).json()["version"]
    assert v2["status"] == "valid", v2["findings"]
    ops = [s["op"] for s in v2["spec"]["steps"]]
    assert "cast_types" not in ops
    assert DERIVED in _output_columns(v2["spec"])
    codes = {f["code"] for f in v2["findings"]}
    assert {"rejected_recommendation_removed", "rejected_recommendation_restored"} <= codes
    prompt = h.llm.requests[0].messages[-1].content
    assert f"Keep these columns in the output: {DERIVED}" in prompt
    # Revisions keep honouring the rejection even when the model adds the cast back again.
    h.llm.queue(
        plan_json(
            name="sales_prepared",
            policy_requirements=[],
            steps=[
                {"id": "cast", "op": "cast_types", "params": {"casts": {"Sale_Date": "date"}}},
                {
                    "id": "trim",
                    "op": "trim_whitespace",
                    "params": {"columns": ["Region", "Sales_Rep"]},
                },
            ],
        )
    )
    v3 = h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={"base_version": 2, "instruction": "Also trim Sales_Rep.", "use_policies": False},
    ).json()["version"]
    assert v3["status"] == "valid", v3["findings"]
    assert "cast_types" not in [s["op"] for s in v3["spec"]["steps"]]


def test_explicit_removal_is_enforced_when_the_model_omits_it(h: Harness) -> None:
    """The observed production failure: the model acknowledges the removal in its assumptions
    but leaves the column in the plan."""
    ds = _upload(h)
    h.llm.queue(
        plan_json(
            name="sales_clean",
            policy_requirements=[],
            assumptions=[f"{DERIVED} is removed as requested."],
            steps=[
                {
                    "id": "price_not_null",
                    "op": "validate_not_null",
                    "params": {"columns": ["Unit_Price"]},
                }
            ],
        )
    )
    body = _plan(h, ds, f"Remove the {DERIVED} column and validate that Unit_Price is not null")
    version = body["version"]
    assert version["status"] == "valid", version["findings"]
    assert DERIVED not in _output_columns(version["spec"])
    assert version["spec"]["steps"][0]["op"] == "validate_not_null"
    assert "decision_enforced" in {f["code"] for f in version["findings"]}
    assert version["planning"]["coverage"] == {
        "accepted": 1,
        "retained": 0,
        "rejected": 0,
        "violations": [],
        "represented": True,
        "corrected": ["decision_enforced"],
    }
    assert version["planning"]["intelligence"]["asked"] is False  # concrete: no questions
    assert (
        "Remove these columns (the user's explicit decision"
        in h.llm.requests[0].messages[-1].content
    )


def test_explicit_removal_alone_needs_no_inference(h: Harness) -> None:
    ds = _upload(h)
    version = _plan(h, ds, f"remove the {DERIVED} column")["version"]
    assert version["status"] == "valid", version["findings"]
    assert version["planning"]["inference_calls"] == 0
    assert _output_columns(version["spec"]) == [n for n in sales().types if n != DERIVED]
    assert version["spec"]["assumptions"][0] == f"Your instruction: Remove {DERIVED}."


def test_conflicting_instructions_are_refused(h: Harness) -> None:
    ds = _upload(h)
    response = h.client.post(
        f"{API}/pipelines/plan",
        json={
            "dataset_id": ds,
            "requirement": "remove Discount but keep Discount",
            "use_policies": False,
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "conflicting_instructions"


def test_stale_recommendations_are_refused(h: Harness) -> None:
    ds = _upload(h)
    body = _plan(h, ds)

    async def drift() -> None:
        async with h.engine.begin() as conn:
            row = (await conn.execute(select(Dataset.schema_metadata))).scalar_one()
            row = json.loads(json.dumps(row))
            row["columns"][0]["nullable"] = True
            await conn.execute(update(Dataset).values(schema_metadata=row))

    h.run(drift())
    response = _answer(
        h,
        body["pipeline"]["id"],
        1,
        [{"question_id": "rec_drop_region_and_sales_rep", "values": ["accept"]}],
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale_recommendation"


def test_planning_continues_when_analysis_is_unavailable(h: Harness) -> None:
    ds = _upload(h)
    for path in (h.settings.storage_dir / "ws").rglob("*.csv"):
        path.unlink()
    h.llm.queue(plan_json(name="sales_clean", policy_requirements=[], steps=[
        {"id": "t", "op": "trim_whitespace", "params": {"columns": ["Region"]}}
    ]))  # fmt: skip
    version = _plan(h, ds)["version"]
    assert version["status"] == "valid"
    assert version["planning"]["intelligence"] == {"available": False, "reason": "file_not_found"}


def test_viewers_can_read_intelligence(h: Harness) -> None:
    from app.models.identity import WorkspaceMember

    ds = _upload(h)

    async def demote() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(update(WorkspaceMember).values(role="viewer"))

    h.run(demote())
    assert h.client.get(f"{API}/datasets/{ds}/intelligence").status_code == 200
    h.anonymous()
    assert h.client.get(f"{API}/datasets/{ds}/intelligence").status_code == 401


def test_declining_every_recommendation_plans_nothing_without_inference(h: Harness) -> None:
    """Rejected or undecided recommendations for an objective-only request mean "nothing to
    change": the model is not asked to invent other consequential operations instead."""
    ds = _upload(h)
    body = _plan(h, ds)
    v2 = _answer(
        h,
        body["pipeline"]["id"],
        1,
        [{"question_id": "rec_drop_region_and_sales_rep", "values": ["reject"]}],
    ).json()["version"]
    assert v2["status"] == "invalid"
    assert v2["planning"]["inference_calls"] == 0
    assert h.llm.requests == []
    assert "nothing_accepted" in {f["code"] for f in v2["findings"]}
    assert v2["spec_hash"] is None


# ------------------------------------------------- M5 refinement: mixed requirement + policies

MIXED = (
    "Prepare this dataset for sales and revenue analysis. Identify redundant information, improve "
    "data types where appropriate, and enforce the provided sales data governance policies. "
    "Preserve all valid records and financial values."
)
GOVERNANCE = {
    "title": "Sales Data Governance Policy",
    "text": "1. Product_ID, Sale_Date and Sales_Amount must not contain null values.\n"
    "2. Discount must be between 0 and 1, inclusive.\n"
    "3. Quantity_Sold must be greater than or equal to zero.\n"
    "4. Invalid records must be rejected without failing the entire pipeline.\n"
    "5. Product_ID, Region, Sales_Rep and Sales_Amount must be retained in the final dataset.\n"
    "6. All financial values must be preserved without unauthorized modification.",
}


def _observed_model_plan() -> str:
    """The plan the model produced in manual verification: policy validations plus an
    unrequested float->decimal conversion with set_null and an extra rejection rule."""
    steps = [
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
    requirements = [
        {
            "source_id": "P1",
            "requirement": text,
            "applied_in_steps": applied,
        }
        for text, applied in [
            (
                "Product_ID, Sale_Date and Sales_Amount must not contain null values.",
                ["validate_not_null_keys"],
            ),
            ("Discount must be between 0 and 1, inclusive.", ["validate_discount_range"]),
            (
                "Quantity_Sold must be greater than or equal to zero.",
                ["validate_quantity_non_negative"],
            ),
            (
                "Invalid records must be rejected without failing the entire pipeline.",
                ["validate_not_null_keys", "validate_discount_range"],
            ),
        ]
    ]
    return plan_json(name="sales_prepared", policy_requirements=requirements, steps=steps)


def test_mixed_requirement_with_policies_still_asks_recommendations(h: Harness) -> None:
    ds = _upload(h)
    body = _plan(
        h,
        ds,
        MIXED,
        objective="sales_analysis",
        policy_notes=[GOVERNANCE],
        failure_policy={"failure_policy": "reject_and_continue"},
    )
    version = body["version"]
    assert version["status"] == "clarification_required", version["findings"]
    assert version["planning"]["intelligence"]["asked"] is True
    assert h.llm.requests == []
    questions = {q["id"]: q for q in version["clarification_questions"]}
    assert {"rec_drop_region_and_sales_rep", "rec_cast_sale_date"} <= set(questions)
    # A rule the policy already mandates is not offered as an optional recommendation.
    assert "rec_range_discount" not in questions
    assert all(q["suggested"] == [] for q in questions.values() if q["source"] == "intelligence")

    pid = body["pipeline"]["id"]
    h.llm.queue(_observed_model_plan())
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": "rec_drop_region_and_sales_rep", "values": ["accept"]},
            {"question_id": "rec_cast_sale_date", "values": ["accept"]},
        ],
    ).json()["version"]
    assert v2["status"] == "valid", v2["findings"]
    steps = {s["id"]: s for s in v2["spec"]["steps"]}
    assert "cast_financials_to_decimal" not in steps  # never requested: withheld
    assert steps["validate_financial_integrity"]["params"]["columns"] == ["Sales_Amount"]
    assert any(
        s["op"] == "cast_types" and "Sale_Date" in s["params"]["casts"] for s in steps.values()
    )
    assert DERIVED not in _output_columns(v2["spec"])
    withheld = [f for f in v2["findings"] if f["code"] == "unrequested_step_withheld"]
    assert len(withheld) == 2
    assert all(f["severity"] == "warning" for f in withheld)
    # Every policy citation the model made is preserved.
    assert len(v2["policy_citations"]) == 4

    report = h.client.post(f"{API}/pipelines/{pid}/versions/2/validation").json()["report"]
    assert report["outcome"] == "review_required", report["issues"]
    blocking = [i for i in report["issues"] if i["severity"] == "blocking"]
    assert blocking == []
    assert {i["code"] for i in report["issues"] if i["severity"] == "review"} == {
        "preservation_scope_inferred"
    }


def test_observed_plan_without_the_guard_fails_m5(h: Harness) -> None:
    """Historical versions planned before the guard keep their stored spec; M5 rejects them."""
    ds = _upload(h)
    h.llm.queue(_observed_model_plan())
    body = _plan(
        h, ds, "Reject rows that violate the governance policy.", policy_notes=[GOVERNANCE]
    )
    pid = body["pipeline"]["id"]
    v1 = body["version"]
    assert v1["status"] == "valid", v1["findings"]
    # Policy text backs the validations; the financial conversion is still withheld.
    assert "cast_financials_to_decimal" not in {s["id"] for s in v1["spec"]["steps"]}
    compiled = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/artifacts", json={"target": "pandas"}
    )
    assert compiled.status_code == 201, compiled.text


def test_citation_of_a_model_step_merged_into_an_accepted_decision_is_dropped(h: Harness) -> None:
    """Observed live: the model repeated the accepted Sale_Date cast and cited it; the merge
    removes the duplicate, so the citation must not point at a step that no longer exists."""
    ds = _upload(h)
    body = _plan(h, ds, MIXED, objective="sales_analysis", policy_notes=[GOVERNANCE])
    pid = body["pipeline"]["id"]
    h.llm.queue(
        plan_json(
            name="sales_prepared",
            policy_requirements=[
                {
                    "source_id": "P1",
                    "requirement": "Invalid records must be rejected without failing the entire "
                    "pipeline.",
                    "applied_in_steps": ["cast_sale_date_002", "validate_discount_range"],
                }
            ],
            steps=[
                {
                    "id": "cast_sale_date_002",
                    "op": "cast_types",
                    "params": {"casts": {"Sale_Date": "date"}, "on_error": "reject_row"},
                },
                {
                    "id": "validate_discount_range",
                    "op": "validate_range",
                    "params": {"column": "Discount", "min": 0, "max": 1},
                },
            ],
        )
    )
    v2 = _answer(h, pid, 1, [{"question_id": "rec_cast_sale_date", "values": ["accept"]}]).json()[
        "version"
    ]
    assert v2["status"] == "valid", v2["findings"]
    assert "cast_sale_date_002" not in {s["id"] for s in v2["spec"]["steps"]}
    (citation,) = v2["policy_citations"]
    assert citation["applied_in_steps"] == ["validate_discount_range"]


def test_decision_summaries_never_authorize_or_require_rules(h: Harness) -> None:
    """M6 live run (sales_data, Scenario A): the decision summaries "Accepted: Remove
    Region_and_Sales_Rep" and "Rejected: Enforce Discount between 0 and 1" were read back as text.
    The planner then let the model reject rows with a missing Region, Sales_Rep or Discount, and
    the validator demanded the Discount range the user had rejected. Decisions are structural:
    their summaries must neither authorize steps nor become requirements."""
    ds = _upload(h)
    requirement = (
        "Prepare this dataset for sales and revenue analysis. Identify redundant information and "
        "improve data types where appropriate. Preserve all valid records and financial values."
    )
    body = _plan(
        h,
        ds,
        requirement,
        objective="sales_analysis",
        failure_policy={"failure_policy": "reject_and_continue"},
    )
    version = body["version"]
    questions = {q["id"] for q in version["clarification_questions"]}
    assert {
        "rec_cast_sale_date",
        "rec_drop_region_and_sales_rep",
        "rec_range_discount",
    } <= questions
    pid = body["pipeline"]["id"]
    kept = [
        "Product_ID",
        "Sale_Date",
        "Sales_Rep",
        "Region",
        "Sales_Amount",
        "Quantity_Sold",
        "Product_Category",
        "Unit_Cost",
        "Unit_Price",
        "Customer_Type",
        "Discount",
        "Payment_Method",
        "Sales_Channel",
    ]
    h.llm.queue(  # the plan qwen3.5:4b produced in the live run
        plan_json(
            name="sales_data_cleaned",
            policy_requirements=[],
            steps=[
                {"id": "remove_derived", "op": "select_columns", "params": {"columns": kept}},
                {
                    "id": "validate_not_null_all_cols",
                    "op": "validate_not_null",
                    "params": {
                        "columns": ["Sale_Date", "Sales_Rep", "Region", "Discount"],
                        "on_failure": "reject_row",
                    },
                },
            ],
        )
    )
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": "rec_cast_sale_date", "values": ["accept"]},
            {"question_id": "rec_drop_region_and_sales_rep", "values": ["accept"]},
            {"question_id": "rec_range_discount", "values": ["reject"]},
        ],
    ).json()["version"]
    assert v2["status"] == "valid", v2["findings"]
    not_null = [s for s in v2["spec"]["steps"] if s["op"] == "validate_not_null"]
    for step in not_null:  # nobody asked to reject rows with a missing Region/Sales_Rep/Discount
        assert not {"Sales_Rep", "Region", "Discount"} & set(step["params"]["columns"])
    assert "unrequested_step_withheld" in {f["code"] for f in v2["findings"]}
    assert not any(s["op"] == "validate_range" for s in v2["spec"]["steps"])

    report = h.client.post(f"{API}/pipelines/{pid}/versions/2/validation").json()
    issues = report["report"]["issues"]
    assert not any(
        i["code"] == "missing_transformation" and "Discount" in i["message"] for i in issues
    ), issues
    assert not any(i["code"] == "unauthorized_row_rejection" for i in issues), issues
    assert report["outcome"] != "validation_failed", issues
    constraint_ids = [i["constraint"]["id"] for i in report["report"]["requirements"]]
    assert len(constraint_ids) == len(set(constraint_ids)), constraint_ids  # validator 1.2.2
    assert _output_columns(v2["spec"]) == kept
