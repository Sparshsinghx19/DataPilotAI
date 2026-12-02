"""M4.1 refinement: pipeline-level failure policies through the planning API (spec 1.1), policy
persistence across revisions, the policy-backed floor, historical v1.0 compatibility and the
backend-measured planning metrics."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import update

from app.models.pipeline import PipelineVersion
from app.pipelines.spec import PipelineSpec
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import _dataset, _plan, _policy, plan_json
from tests.knowledge.test_pipelines_schema_only import SCHEMA

API = "/api/v1"
WARN_25 = {"failure_policy": "reject_and_warn", "rejection_threshold_percent": 25}


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
    )
    yield from build_harness(settings)


def _revise(h: Harness, pid: str, **body: Any) -> Any:
    return h.client.post(f"{API}/pipelines/{pid}/versions", json={"use_policies": False, **body})


def test_new_plans_default_to_reject_and_continue_on_spec_1_1(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    v = _plan(h, ds, use_policies=False).json()["version"]
    assert v["status"] == "valid"
    assert v["spec"]["spec_version"] == "1.1"
    assert v["spec"]["quality"] == {
        "failure_policy": "reject_and_continue",
        "rejection_threshold_percent": None,
        "rejected_rows_output": True,
    }
    assert v["failure_policy"] == {
        "mode": "reject_and_continue",
        "label": "Reject and continue",
        "threshold_basis_points": None,
        "rows_basis": 4,
        "rejection_limit": None,
        "triggered_at": None,
    }
    assert any(
        a.startswith("Failure policy: Reject and continue") for a in v["spec"]["assumptions"]
    )
    assert v["planning"]["failure_policy"]["requested"] is None


def test_selected_policy_gives_exact_counts_for_the_profiled_dataset(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    v = _plan(h, ds, use_policies=False, failure_policy=WARN_25).json()["version"]
    assert v["spec"]["quality"]["failure_policy"] == "reject_and_warn"
    summary = v["failure_policy"]
    # 4 profiled rows x 25 % = 1 permitted rejected row; the 2nd triggers the warning.
    assert (summary["rows_basis"], summary["rejection_limit"], summary["triggered_at"]) == (4, 1, 2)
    assert summary["threshold_basis_points"] == 2500


@pytest.mark.parametrize(
    "policy",
    [
        {"failure_policy": "reject_and_warn"},
        {"failure_policy": "reject_and_fail_above_threshold", "rejection_threshold_percent": 1.234},
        {"failure_policy": "reject_and_warn", "rejection_threshold_percent": 100.5},
        {"failure_policy": "reject_and_warn", "rejection_threshold_percent": -1},
        {"failure_policy": "strict", "rejection_threshold_percent": 5},
        {"failure_policy": "reject_and_continue", "rejection_threshold_percent": 5},
        {"failure_policy": "reject_and_warn", "rejection_threshold_percent": True},
        {"failure_policy": "drop_everything"},
    ],
)
def test_invalid_policy_parameters_are_rejected(h: Harness, policy: dict[str, Any]) -> None:
    ds = _dataset(h)
    r = _plan(h, ds, use_policies=False, failure_policy=policy)
    assert r.status_code == 422
    assert "error" in r.json()


def test_policy_only_revision_is_deterministic_and_keeps_everything_else(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    first = _plan(h, ds, use_policies=False).json()
    pid, v1 = first["pipeline"]["id"], first["version"]
    calls = len(h.llm.requests)
    strict = {"failure_policy": "reject_and_fail_above_threshold", "rejection_threshold_percent": 0}
    r = _revise(h, pid, base_version=1, failure_policy=strict)
    assert r.status_code == 201, r.text
    v2 = r.json()["version"]
    assert len(h.llm.requests) == calls  # no model call
    assert v2["version"] == 2
    assert v2["status"] == "valid"
    assert v2["spec"]["steps"] == v1["spec"]["steps"]
    assert v2["spec"]["quality"]["rejection_threshold_percent"] == 0
    assert v2["spec_hash"] != v1["spec_hash"]
    assert v2["failure_policy"]["rejection_limit"] == 0  # 0 %: the first rejection fails
    assert v2["failure_policy"]["triggered_at"] == 1
    t = v2["planning"]
    assert (t["inference_calls"], t["prompt_tokens"], t["completion_tokens"]) == (0, 0, 0)
    assert t["timings"]["analysis_ms"] is None  # not performed, not zero
    assert t["timings"]["total_ms"] > 0
    # Version 1 is immutable.
    old = h.client.get(f"{API}/pipelines/{pid}/versions/1").json()
    assert old["spec"]["quality"]["failure_policy"] == "reject_and_continue"
    assert old["spec_hash"] == v1["spec_hash"]


def test_revisions_preserve_the_policy_unless_changed(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    pid = _plan(h, ds, use_policies=False, failure_policy=WARN_25).json()["pipeline"]["id"]
    h.llm.queue(plan_json(policy_requirements=[]))
    v2 = _revise(h, pid, base_version=1, instruction="Also trim status").json()["version"]
    assert v2["spec"]["quality"]["failure_policy"] == "reject_and_warn"
    assert v2["spec"]["quality"]["rejection_threshold_percent"] == 25
    h.llm.queue(plan_json(policy_requirements=[]))
    v3 = _revise(
        h,
        pid,
        base_version=2,
        instruction="Keep going",
        failure_policy={"failure_policy": "strict"},
    ).json()["version"]
    assert v3["spec"]["quality"]["failure_policy"] == "strict"


def test_policy_backed_failure_policy_is_a_floor(h: Harness) -> None:
    ds = _dataset(h)
    _policy(h)
    backed = plan_json(
        quality={"failure_policy": "strict"},
        policy_requirements=[
            {
                "source_id": "S1",
                "requirement": "Negative amounts must be rejected.",
                "applied_in_steps": ["amount_range", "quality"],
            }
        ],
    )
    h.llm.queue(backed)
    body = _plan(h, ds, failure_policy={"failure_policy": "reject_and_continue"}).json()
    v1, pid = body["version"], body["pipeline"]["id"]
    assert v1["status"] == "valid", v1["findings"]
    assert v1["spec"]["quality"]["failure_policy"] == "strict"
    assert "failure_policy_kept_stricter" in {f["code"] for f in v1["findings"]}
    # A permissive policy-only revision cannot weaken it either.
    v2 = _revise(h, pid, base_version=1, failure_policy={"failure_policy": "reject_and_continue"})
    assert v2.status_code == 201, v2.text
    assert v2.json()["version"]["spec"]["quality"]["failure_policy"] == "strict"
    assert "failure_policy_kept_stricter" in {f["code"] for f in v2.json()["version"]["findings"]}
    # Nor a model revision that drops the proposal: the baseline's policy-backed floor holds.
    h.llm.queue(plan_json())
    v3 = _revise(
        h,
        pid,
        base_version=2,
        instruction="relax",
        use_policies=True,
        failure_policy={"failure_policy": "reject_and_warn", "rejection_threshold_percent": 50},
    ).json()["version"]
    assert v3["spec"]["quality"]["failure_policy"] == "strict"


def test_uncited_model_policy_is_ignored(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[], quality={"failure_policy": "strict"}))
    v = _plan(h, ds, use_policies=False).json()["version"]
    assert v["spec"]["quality"]["failure_policy"] == "reject_and_continue"
    assert "failure_policy_not_policy_backed" in {f["code"] for f in v["findings"]}


def test_legacy_quality_from_the_model_does_not_break_planning(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(
        plan_json(
            policy_requirements=[],
            quality={"max_rejected_ratio": 0.05, "rejected_rows_output": True},
        )
    )
    v = _plan(h, ds, use_policies=False).json()["version"]
    assert v["status"] == "valid"
    assert v["spec"]["quality"]["failure_policy"] == "reject_and_continue"


def test_historical_v1_0_versions_keep_their_behaviour(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    body = _plan(h, ds, use_policies=False).json()
    pid, vid = body["pipeline"]["id"], body["version"]["id"]
    legacy = dict(body["version"]["spec"])
    legacy["spec_version"] = "1.0"
    legacy["quality"] = {"max_rejected_ratio": 0.05, "rejected_rows_output": True}
    # The pre-1.1 hash algorithm: sha256 of the canonical JSON of the stored document.
    canonical = json.dumps(legacy, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    legacy_hash = hashlib.sha256(canonical.encode()).hexdigest()
    assert PipelineSpec.model_validate(legacy).content_hash() == legacy_hash

    async def store() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(
                update(PipelineVersion)
                .where(PipelineVersion.id == UUID(vid))
                .values(spec=legacy, spec_hash=legacy_hash)
            )

    h.run(store())
    v1 = h.client.get(f"{API}/pipelines/{pid}/versions/1").json()
    assert v1["failure_policy"]["mode"] == "legacy_max_ratio"
    # Still compiles (hash re-check passes) and keeps the legacy threshold in generated code.
    art = h.client.post(f"{API}/pipelines/{pid}/versions/1/artifacts", json={"target": "pandas"})
    assert art.status_code in (200, 201), art.text
    files = h.client.get(f"{API}/pipelines/{pid}/artifacts/{art.json()['id']}").json()
    code = next(f["content"] for f in files["files"] if f["path"] == "pipeline.py")
    assert "'mode': 'legacy_max_ratio', 'max_ratio': 0.05" in code
    # A model revision does not silently migrate it to reject-and-continue.
    h.llm.queue(plan_json(policy_requirements=[]))
    v2 = _revise(h, pid, base_version=1, instruction="Also trim status").json()["version"]
    assert v2["spec"]["spec_version"] == "1.0"
    assert v2["spec"]["quality"] == {"max_rejected_ratio": 0.05, "rejected_rows_output": True}
    # An explicit selection moves it to spec 1.1.
    v3 = _revise(h, pid, base_version=2, failure_policy={"failure_policy": "strict"}).json()
    assert v3["version"]["spec"]["spec_version"] == "1.1"


def test_schema_only_sources_have_no_profiled_row_basis(h: Harness) -> None:
    h.llm.queue(plan_json(policy_requirements=[]))
    r = h.client.post(
        f"{API}/pipelines/plan",
        json={
            "schema_source": SCHEMA,
            "requirement": "Clean the orders and reject negative amounts.",
            "use_policies": False,
            "failure_policy": WARN_25,
        },
    )
    v = r.json()["version"]
    assert v["status"] == "valid", v["findings"]
    assert v["failure_policy"]["rows_basis"] is None  # metadata row_count is not a profile
    assert v["failure_policy"]["rejection_limit"] is None


def test_policy_request_survives_clarification(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(
        json.dumps({"status": "clarification_required", "clarification_questions": ["Which?"]})
    )
    first = _plan(h, ds, use_policies=False, failure_policy={"failure_policy": "strict"}).json()
    assert first["version"]["status"] == "clarification_required"
    pid = first["pipeline"]["id"]
    h.llm.queue(plan_json(policy_requirements=[]))
    questions = first["version"]["clarification_questions"]
    answers = [{"question_id": q["id"], "values": [], "custom": "all of them"} for q in questions]
    v2 = _revise(h, pid, base_version=1, answers=answers).json()["version"]
    assert v2["status"] == "valid", v2["findings"]
    assert v2["spec"]["quality"]["failure_policy"] == "strict"


def test_planning_metrics_are_measured_with_precision(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    t = _plan(h, ds, use_policies=False).json()["version"]["planning"]
    timings = t["timings"]
    assert timings["total_ms"] > 0
    assert timings["total_ms"] >= timings["planning_ms"] >= timings["inference_ms"] >= 0
    assert timings["analysis_ms"] is not None
    assert timings["analysis_ms"] >= 0
    assert t["inference_calls"] == 1


def test_policy_only_revision_requires_a_valid_base(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(
        json.dumps({"status": "clarification_required", "clarification_questions": ["Which?"]})
    )
    pid = _plan(h, ds, use_policies=False).json()["pipeline"]["id"]
    r = _revise(h, pid, base_version=1, failure_policy={"failure_policy": "strict"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "version_not_valid"
