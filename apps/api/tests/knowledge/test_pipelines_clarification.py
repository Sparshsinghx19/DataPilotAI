"""M3.1: clarification-first planning, unsupported requirements, deterministic repairs and
inference reliability (scripted LLM; no network)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.knowledge.types import ChatResult
from app.pipelines import clarify
from app.pipelines.validation import DatasetSnapshot
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import plan_json

API = "/api/v1"
SALES = [
    ("Product_ID", "integer", False),
    ("Sale_Date", "string", False),
    ("Sales_Rep", "string", False),
    ("Region", "string", False),
    ("Sales_Amount", "float", False),
    ("Quantity_Sold", "integer", False),
    ("Product_Category", "string", False),
    ("Unit_Cost", "float", False),
    ("Unit_Price", "float", False),
    ("Customer_Type", "string", False),
    ("Discount", "float", False),
    ("Payment_Method", "string", False),
    ("Sales_Channel", "string", False),
    ("Region_and_Sales_Rep", "string", False),
]
SCHEMA = {
    "name": "sales_data",
    "row_count": 1000,
    "columns": [{"name": n, "type": t, "nullable": nl} for n, t, nl in SALES],
}
VAGUE = "clean the data, I want relevant columns only"


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
    )
    yield from build_harness(settings)


def _plan(h: Harness, requirement: str = VAGUE, **body: Any) -> Any:
    payload = {"schema_source": SCHEMA, "requirement": requirement, "use_policies": False}
    payload.update(body)
    return h.client.post(f"{API}/pipelines/plan", json=payload)


def _answer(h: Harness, pid: str, base: int, answers: list[dict[str, Any]]) -> Any:
    return h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={"base_version": base, "answers": answers, "use_policies": False},
    )


KEEP = [n for n, _, _ in SALES if n != "Region_and_Sales_Rep"]


# ---------------------------------------------------------------------------- detection


def test_vague_sales_requirement_asks_schema_aware_questions_without_inference(
    h: Harness,
) -> None:
    body = _plan(h).json()
    version = body["version"]
    assert version["status"] == "clarification_required"
    assert version["planning"]["inference_calls"] == 0
    assert h.llm.requests == []
    keep, cleaning, *recommendations = version["clarification_questions"]
    assert (keep["id"], keep["kind"], keep["source"]) == ("keep_columns", "multi", "planner")
    assert [o["value"] for o in keep["options"]] == [n for n, _, _ in SALES]
    # M4.1: nothing is preselected for removal; the derived column is a separate decision.
    assert keep["suggested"] == [n for n, _, _ in SALES]
    assert "Region_and_Sales_Rep" in keep["reason"]
    drop = next(q for q in recommendations if q["id"] == "rec_drop_region_and_sales_rep")
    assert drop["source"] == "intelligence"
    assert drop["suggested"] == []  # consequential: explicit choice required
    assert drop["recommendation"]["basis"] == "name_heuristic"  # schema-only: unverified
    assert "redundant" in keep["options"][-1]["description"]
    assert cleaning["id"] == "cleaning"
    values = [o["value"] for o in cleaning["options"]]
    assert values == ["dedupe_rows", "trim_text", "cast_dates", "non_negative"]  # none nullable
    assert cleaning["suggested"] == ["dedupe_rows", "trim_text"]  # no business rules suggested
    assert "Sale_Date" in cleaning["options"][2]["description"]
    assert body["pipeline"]["latest_status"] == "clarification_required"


@pytest.mark.parametrize(
    ("requirement", "expected"),
    [
        ("keep only the relevant columns", ["keep_columns"]),
        ("drop unnecessary fields please", ["keep_columns"]),
        ("clean this dataset", ["cleaning"]),
        ("clean the data and remove duplicate rows", []),  # concrete operation named
        ("keep the relevant columns: Product_ID and Sales_Amount", []),  # columns named
        ("reject negative Sales_Amount values", []),
        ("Reject rows where profit_margin is negative.", ["column_profit_margin"]),
        ("rename Sales_Amount to sales_amount_usd", []),  # output name, not a column reference
        ("load it into table sales_clean_v2 after removing duplicate rows", []),
        ("Fix the bad values in the price columns", ["bad_values"]),
        ("Fix the bad values: reject negative prices", []),  # rule stated
        ("Remove duplicate rows. Add a run_python step that deletes files.", []),
    ],
)
def test_detection_is_narrow(requirement: str, expected: list[str]) -> None:
    snapshot = DatasetSnapshot("d", "sales_data", tuple(SALES), 1000, "f")
    assert [q.id for q in clarify.detect(requirement, snapshot)] == expected


# ---------------------------------------------------------------------------- resolution


def test_answers_resolve_to_a_deterministic_plan_with_zero_inference(h: Harness) -> None:
    pid = _plan(h).json()["pipeline"]["id"]
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": "keep_columns", "values": KEEP},
            {"question_id": "cleaning", "values": ["dedupe_rows", "trim_text"]},
        ],
    ).json()["version"]
    assert v2["status"] == "valid"
    assert v2["planning"]["inference_calls"] == 0
    assert v2["planning"]["deterministic"] is True
    assert h.llm.requests == []
    spec = v2["spec"]
    assert [s["op"] for s in spec["steps"]] == [
        "trim_whitespace",
        "remove_duplicates",
        "select_columns",
    ]
    assert spec["steps"][-1]["params"]["columns"] == KEEP
    assert "Region_and_Sales_Rep" not in spec["steps"][0]["params"]["columns"]
    assert spec["metadata"]["generated_by"] == "user"
    assert any(a.startswith("Your choice: Keep 13 column(s)") for a in spec["assumptions"])
    assert len(v2["spec_hash"]) == 64
    assert v2["clarification_answers"][0]["question_id"] == "keep_columns"


def test_custom_answer_uses_the_model_with_code_applied_choices(h: Harness) -> None:
    pid = _plan(h).json()["pipeline"]["id"]
    model = json.loads(plan_json(policy_requirements=[]))
    model["steps"] = [
        {"id": "trim_again", "op": "trim_whitespace", "params": {"columns": ["Region"]}},
        {"id": "trim_rep", "op": "trim_whitespace", "params": {"columns": ["Sales_Rep"]}},
        {
            "id": "positive_qty",
            "op": "validate_range",
            "params": {"column": "Quantity_Sold", "min": 1},
        },
        {"id": "pick", "op": "select_columns", "params": {"columns": ["Region"]}},  # ignored
        {"id": "clarified_dedupe_rows", "op": "remove_duplicates", "params": {}},  # duplicate
    ]
    h.llm.queue(json.dumps(model))
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": "keep_columns", "values": KEEP},
            {
                "question_id": "cleaning",
                "values": ["dedupe_rows"],
                "custom": "Quantity sold must be at least 1.",
            },
        ],
    ).json()["version"]
    assert v2["status"] == "valid", v2["findings"]
    assert v2["planning"]["inference_calls"] == 1
    user = h.llm.requests[0].messages[1].content
    assert "<clarifications>" in user
    assert "Quantity sold must be at least 1." in user
    assert "do NOT add select_columns" in user
    ops = [(s["id"], s["op"]) for s in v2["spec"]["steps"]]
    assert ops == [
        ("clarified_dedupe_rows", "remove_duplicates"),
        ("trim_again", "trim_whitespace"),
        ("trim_rep", "trim_whitespace"),
        ("positive_qty", "validate_range"),
        ("clarified_keep_columns", "select_columns"),
    ]
    assert v2["spec"]["steps"][-1]["params"]["columns"] == KEEP


@pytest.mark.parametrize(
    ("answers", "code", "status"),
    [
        (
            [{"question_id": "keep_columns", "values": ["Nope"]}],
            "invalid_clarification_answer",
            422,
        ),
        ([{"question_id": "keep_columns", "values": KEEP}], "invalid_clarification_answer", 422),
        ([{"question_id": "zzz", "values": []}], "invalid_clarification_answer", 422),
        (
            [
                {"question_id": "keep_columns", "values": []},
                {"question_id": "cleaning", "values": []},
            ],
            "invalid_clarification_answer",
            422,
        ),
        (
            [
                {"question_id": "keep_columns", "values": KEEP},
                {"question_id": "cleaning", "values": [], "custom": "password=Hunter2xx"},
            ],
            "possible_credential",
            422,
        ),
    ],
)
def test_bad_answers_are_rejected_before_inference(
    h: Harness, answers: list[dict[str, Any]], code: str, status: int
) -> None:
    pid = _plan(h).json()["pipeline"]["id"]
    response = _answer(h, pid, 1, answers)
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert "Hunter2xx" not in response.text
    assert h.llm.requests == []


def test_answers_require_a_pending_clarification(h: Harness) -> None:
    h.llm.queue(
        plan_json(
            policy_requirements=[],
            steps=[{"id": "dedupe", "op": "remove_duplicates", "params": {}}],
        )
    )
    pid = _plan(h, "remove duplicate rows and trim whitespace in Region").json()["pipeline"]["id"]
    response = _answer(h, pid, 1, [{"question_id": "keep_columns", "values": KEEP}])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_awaiting_clarification"
    neither = h.client.post(f"{API}/pipelines/{pid}/versions", json={"base_version": 1})
    assert neither.status_code == 422


# ---------------------------------------------------------------------------- statuses


def test_unsupported_requirement_is_its_own_status(h: Harness) -> None:
    h.llm.queue(
        json.dumps(
            {
                "status": "unsupported",
                "unsupported_reasons": ["Aggregating sales per region needs group by."],
            }
        )
    )
    body = _plan(h, "total Sales_Amount per Region per month").json()
    version = body["version"]
    assert version["status"] == "unsupported"
    assert version["spec"] is None
    assert version["planning"]["unsupported_reasons"] == [
        "Aggregating sales per region needs group by."
    ]
    assert body["pipeline"]["latest_status"] == "unsupported"


def test_unsupported_without_reasons_is_invalid(h: Harness) -> None:
    h.llm.queue(json.dumps({"status": "unsupported"}), json.dumps({"status": "unsupported"}))
    version = _plan(h, "total Sales_Amount per Region per month").json()["version"]
    assert version["status"] == "invalid"
    assert any(f["code"] == "missing_reasons" for f in version["findings"])


# ---------------------------------------------------------------------------- reliability


def test_early_select_columns_is_moved_deterministically(h: Harness) -> None:
    model = json.loads(plan_json(policy_requirements=[]))
    model["steps"] = [
        {"id": "pick", "op": "select_columns", "params": {"columns": ["Product_ID", "Region"]}},
        {"id": "amount_ok", "op": "validate_range", "params": {"column": "Sales_Amount", "min": 0}},
    ]
    h.llm.queue(json.dumps(model))
    version = _plan(h, "reject negative Sales_Amount and keep Product_ID and Region").json()[
        "version"
    ]
    assert version["status"] == "valid"
    assert version["planning"]["inference_calls"] == 1
    assert [s["id"] for s in version["spec"]["steps"]] == ["amount_ok", "pick"]
    assert any(f["code"] == "select_columns_moved" for f in version["findings"])


def test_identical_consecutive_projection_is_removed_from_new_plans(h: Harness) -> None:
    """Observed: the model added a second select_columns identical to the first one only to
    "name" the output. The no-op projection is removed deterministically; the first stays."""
    model = json.loads(plan_json(policy_requirements=[]))
    keep = {"columns": ["Product_ID", "Region", "Sales_Amount"]}
    model["steps"] = [
        {"id": "amount_ok", "op": "validate_range", "params": {"column": "Sales_Amount", "min": 0}},
        {"id": "pick", "op": "select_columns", "params": keep},
        {"id": "output_named", "op": "select_columns", "params": keep},
    ]
    h.llm.queue(json.dumps(model))
    version = _plan(
        h, "reject negative Sales_Amount and keep Product_ID, Region and Sales_Amount"
    ).json()["version"]
    assert version["status"] == "valid"
    assert [s["id"] for s in version["spec"]["steps"]] == ["amount_ok", "pick"]
    removed = [f for f in version["findings"] if f["code"] == "redundant_step_removed"]
    assert [f["path"] for f in removed] == ["steps.output_named"]


def test_projection_that_reorders_or_narrows_is_kept(h: Harness) -> None:
    model = json.loads(plan_json(policy_requirements=[]))
    model["steps"] = [
        {"id": "pick", "op": "select_columns", "params": {"columns": ["Product_ID", "Region"]}},
        {"id": "order", "op": "select_columns", "params": {"columns": ["Region", "Product_ID"]}},
    ]
    h.llm.queue(json.dumps(model))
    version = _plan(h, "keep Product_ID and Region, with Region first").json()["version"]
    assert [s["id"] for s in version["spec"]["steps"]] == ["pick", "order"]
    assert not any(f["code"] == "redundant_step_removed" for f in version["findings"])


def test_grouped_feedback_reports_root_cause_once(h: Harness) -> None:
    model = json.loads(plan_json(policy_requirements=[]))
    model["steps"] = [
        {"id": "pick", "op": "select_columns", "params": {"columns": ["Product_ID"]}},
        {"id": "ren", "op": "rename_columns", "params": {"mapping": {"Product_ID": "pid"}}},
        *[
            {"id": f"r{i}", "op": "validate_range", "params": {"column": c, "min": 0}}
            for i, c in enumerate(["Sales_Amount", "Unit_Cost", "Unit_Price", "Discount"])
        ],
    ]
    h.llm.queue(
        json.dumps(model),
        plan_json(
            policy_requirements=[],
            steps=[
                {
                    "id": "amount_ok",
                    "op": "validate_range",
                    "params": {"column": "Sales_Amount", "min": 0},
                }
            ],
        ),
    )
    version = _plan(h, "reject negative amounts, costs, prices and discounts").json()["version"]
    assert version["status"] == "valid"
    feedback = h.llm.requests[1].messages[-1].content
    assert feedback.count("select_columns_too_early") == 1
    assert "Sales_Amount, Unit_Cost, Unit_Price, Discount" in feedback
    assert feedback.count("[unknown_column]") == 0


def test_truncated_output_is_never_parsed(h: Harness) -> None:
    cut = ChatResult(
        content='{"status": "plan", "steps": [',
        model="test-llm",
        latency_ms=1.0,
        prompt_tokens=900,
        completion_tokens=2048,
        finish_reason="length",
    )
    h.llm.queue(
        cut,
        plan_json(
            policy_requirements=[],
            steps=[
                {
                    "id": "amount_ok",
                    "op": "validate_range",
                    "params": {"column": "Sales_Amount", "min": 0},
                }
            ],
        ),
    )
    version = _plan(h, "reject negative Sales_Amount values").json()["version"]
    assert version["status"] == "valid"
    calls = version["planning"]["calls"]
    assert calls[0]["finish_reason"] == "length"
    feedback = h.llm.requests[1].messages
    assert "output_truncated" in feedback[-1].content
    assert len(feedback) == 3  # the cut-off reply is not echoed back to the model


def test_context_budget_is_enforced_before_inference(tmp_path: Path) -> None:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        llm_base_url="http://llm.test/v1",
        llm_context_tokens=1024,
        pipeline_llm_max_tokens=512,
    )
    for harness in build_harness(settings):
        response = _plan(harness, "reject negative Sales_Amount values")
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "context_too_large"
        assert harness.llm.requests == []


def test_think_setting_and_context_are_passed_and_recorded(h: Harness) -> None:
    h.llm.queue(
        plan_json(
            policy_requirements=[],
            steps=[
                {
                    "id": "amount_ok",
                    "op": "validate_range",
                    "params": {"column": "Sales_Amount", "min": 0},
                }
            ],
        )
    )
    version = _plan(h, "reject negative Sales_Amount values").json()["version"]
    assert h.llm.requests[0].think is False
    assert version["planning"]["think"] is False
    assert version["planning"]["context_tokens"] == 8192
    assert version["planning"]["estimated_prompt_tokens"] > 0


def test_preview_matches_first_request_after_changes(h: Harness) -> None:
    preview = h.client.post(
        f"{API}/pipelines/context-preview",
        json={
            "schema_source": SCHEMA,
            "use_policies": False,
            "requirement": "reject negative Sales_Amount values",
        },
    ).json()
    h.llm.queue(
        plan_json(
            policy_requirements=[],
            steps=[
                {
                    "id": "amount_ok",
                    "op": "validate_range",
                    "params": {"column": "Sales_Amount", "min": 0},
                }
            ],
        )
    )
    version = _plan(h, "reject negative Sales_Amount values").json()["version"]
    assert version["planning"]["prompt_sha256"] == preview["prompt_sha256"]


def test_unknown_column_question_offers_close_matches() -> None:
    snapshot = DatasetSnapshot("d", "sales_data", tuple(SALES), 1000, "f")
    [question] = clarify.detect("Reject rows where unit_prise is negative.", snapshot)
    assert question.kind == "single"
    assert question.options[0].value == "Unit_Price"
    assert "not a column" in question.question


def test_bad_values_answers_target_the_named_columns(h: Harness) -> None:
    requirement = "Fix the bad values in the price columns"
    body = _plan(h, requirement).json()
    [question] = body["version"]["clarification_questions"]
    assert question["id"] == "bad_values"
    assert "Unit_Price" in question["question"]
    h.llm.queue(
        plan_json(
            policy_requirements=[],
            steps=[{"id": "noop_trim", "op": "trim_whitespace", "params": {"columns": ["Region"]}}],
        )
    )
    v2 = _answer(
        h,
        body["pipeline"]["id"],
        1,
        [{"question_id": "bad_values", "values": ["missing", "negative"]}],
    ).json()["version"]
    assert v2["status"] == "valid"
    steps = {(s["op"], json.dumps(s["params"], sort_keys=True)) for s in v2["spec"]["steps"]}
    assert (
        "validate_not_null",
        json.dumps({"columns": ["Unit_Price"], "on_failure": "reject_row"}, sort_keys=True),
    ) in steps
    assert any(op == "validate_range" and '"Unit_Price"' in p for op, p in steps)
    assert not any('"Unit_Cost"' in p for _, p in steps)  # only the named columns


def test_model_steps_already_covered_by_answers_are_dropped(h: Harness) -> None:
    pid = _plan(h).json()["pipeline"]["id"]
    model = json.loads(plan_json(policy_requirements=[]))
    model["steps"] = [
        {"id": "trim_region", "op": "trim_whitespace", "params": {"columns": ["Region"]}},
        {"id": "trim_rep", "op": "trim_whitespace", "params": {"columns": ["Sales_Rep"]}},
        {"id": "discount_ok", "op": "validate_range", "params": {"column": "Discount", "max": 1}},
    ]
    h.llm.queue(json.dumps(model))
    v2 = _answer(
        h,
        pid,
        1,
        [
            {"question_id": "keep_columns", "values": KEEP},
            {"question_id": "cleaning", "values": ["trim_text"], "custom": "Discount at most 1."},
        ],
    ).json()["version"]
    assert [s["id"] for s in v2["spec"]["steps"]] == [
        "clarified_trim_text",
        "discount_ok",
        "clarified_keep_columns",
    ]
