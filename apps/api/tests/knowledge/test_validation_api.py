"""M5 validation API: readiness outcomes, persisted version-bound reports, caching, staleness,
isolation, authentication and the no-inference guarantee."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from app.models.validation import PipelineValidationReport
from tests.auth_helpers import DEFAULT_EMAIL
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import _dataset, _plan, plan_json

API = "/api/v1"


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
    )
    yield from build_harness(settings)


def _valid(h: Harness, **body: Any) -> str:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    r = _plan(h, ds, use_policies=False, **body)
    assert r.json()["version"]["status"] == "valid", r.text
    return str(r.json()["pipeline"]["id"])


def _validate(h: Harness, pid: str, version: int = 1, **query: Any) -> Any:
    return h.client.post(f"{API}/pipelines/{pid}/versions/{version}/validation", params=query)


def test_satisfied_plan_is_ready_without_any_model_call(h: Harness) -> None:
    pid = _valid(h)
    calls = len(h.llm.requests)
    r = _validate(h, pid)
    assert r.status_code == 201, r.text
    body = r.json()
    assert len(h.llm.requests) == calls  # deterministic: no inference
    rep = body["report"]
    assert rep["metrics"]["model_calls"] == 0
    kinds = {i["constraint"]["kind"]: i["status"] for i in rep["requirements"]}
    assert kinds["dedupe"] == "satisfied"
    assert kinds["fill_missing"] == "satisfied"
    assert kinds["range"] == "satisfied"
    runs = {x["target"]: x["status"] for x in rep["synthetic"]["runs"]}
    assert runs["pandas"] == "passed"
    assert runs["yaml"] == "passed"
    assert runs["pyspark"] == "compile_only"
    assert runs["sql"] == "unavailable"  # no isolated verification database configured
    assert body["outcome"] == "ready_for_approval", [
        i for i in rep["issues"] if i["severity"] in {"blocking", "review"}
    ]
    assert body["ready"] is True
    assert rep["checks"]["ready_for_human_approval"] is True
    assert rep["impact"]["evidence"] == "records"
    assert rep["spec_hash"] == body["spec_hash"]


def test_reports_are_cached_refreshed_and_listed(h: Harness) -> None:
    pid = _valid(h)
    first = _validate(h, pid).json()
    again = _validate(h, pid)
    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    assert again.json()["cached"] is True
    fresh = _validate(h, pid, refresh=True)
    assert fresh.status_code == 201
    assert fresh.json()["id"] != first["id"]
    got = h.client.get(f"{API}/pipelines/{pid}/versions/1/validation").json()
    assert got["id"] == fresh.json()["id"]
    items = h.client.get(f"{API}/pipelines/{pid}/validations").json()["items"]
    assert len(items) == 2


def test_stale_reports_never_authorise(h: Harness) -> None:
    pid = _valid(h)
    rid = _validate(h, pid).json()["id"]

    async def age() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(
                update(PipelineValidationReport)
                .where(PipelineValidationReport.id == __import__("uuid").UUID(rid))
                .values(validator_version="0.0.1", spec_hash="0" * 64)
            )

    h.run(age())
    got = h.client.get(f"{API}/pipelines/{pid}/versions/1/validation").json()
    assert got["stale"] is True
    assert got["ready"] is False
    assert "the specification changed" in got["stale_reasons"]
    assert "the validator was upgraded" in got["stale_reasons"]
    # A stale report is not reused: validating again produces a new bound report.
    r = _validate(h, pid)
    assert r.status_code == 201
    assert r.json()["stale"] is False


def test_missing_filter_blocks_readiness(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    r = h.client.post(
        f"{API}/pipelines/plan",
        json={
            "dataset_id": ds,
            "use_policies": False,
            "requirement": "Remove duplicate transaction ids, fill missing customer ids with "
            "UNKNOWN, reject negative amounts and keep only rows where status is paid.",
        },
    )
    pid = r.json()["pipeline"]["id"]
    body = _validate(h, pid).json()
    assert body["outcome"] == "validation_failed"
    codes = {i["code"] for i in body["report"]["issues"] if i["severity"] == "blocking"}
    assert "missing_filter" in codes
    item = next(i for i in body["report"]["requirements"] if i["constraint"]["kind"] == "filter")
    assert item["status"] == "violated"
    assert item["suggestion"]
    assert body["report"]["checks"]["requirements_satisfied"] is False
    assert body["report"]["checks"]["structurally_valid"] is True


def test_review_flag_and_new_versions(h: Harness) -> None:
    pid = _valid(h)
    _validate(h, pid)
    v2 = h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={
            "base_version": 1,
            "use_policies": False,
            "failure_policy": {"failure_policy": "strict"},
        },
    )
    assert v2.status_code == 201
    assert h.client.get(f"{API}/pipelines/{pid}/versions/2/validation").status_code == 404
    rep = _validate(h, pid, 2).json()
    assert rep["version"] == 2
    assert rep["spec_hash"] != h.client.get(f"{API}/pipelines/{pid}/versions/1").json()["spec_hash"]


def test_only_valid_versions_are_validated(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(json.dumps({"status": "clarification_required", "clarification_questions": ["?"]}))
    pid = _plan(h, ds, use_policies=False).json()["pipeline"]["id"]
    r = _validate(h, pid)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "version_not_valid"


def test_isolation_authentication_and_csrf(h: Harness) -> None:
    pid = _valid(h)
    _validate(h, pid)
    h.as_user("mallory@example.com")
    for method, path in (
        ("post", f"/pipelines/{pid}/versions/1/validation"),
        ("get", f"/pipelines/{pid}/versions/1/validation"),
        ("get", f"/pipelines/{pid}/validations"),
    ):
        resp = getattr(h.client, method)(f"{API}{path}")
        assert resp.status_code == 404, path
        assert "clean_transactions" not in resp.text
    h.as_user(DEFAULT_EMAIL)
    no_csrf = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/validation", headers={"X-DataPilot-Client": "x"}
    )
    assert no_csrf.status_code == 403
    h.anonymous()
    assert h.client.get(f"{API}/pipelines/{pid}/validations").status_code == 401
