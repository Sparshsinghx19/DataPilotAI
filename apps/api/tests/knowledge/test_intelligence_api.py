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
