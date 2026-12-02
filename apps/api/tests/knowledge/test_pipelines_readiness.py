"""M3 readiness gate: revision integrity, privacy boundaries, context-preview exactness, provider
disclosure and the M4 hand-off (scripted LLM; no network)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.context import WorkspaceContext
from app.core.errors import AppError
from app.models.pipeline import PipelineVersion
from app.pipelines.privacy import find_credential, redact_credentials
from app.pipelines.spec import PipelineSpec
from app.pipelines.validation import constraint_regressions, mandatory_constraints
from app.services.pipelines import provider_endpoint, spec_for_compilation
from tests.auth_helpers import DEFAULT_USER_ID
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import CSV, POLICY, REQUIREMENT, plan_json

API = "/api/v1"
RAW_VALUES = ("refunded", "30.25", "10.5", '"t1"', '"c3"', "'t1'")


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
    )
    yield from build_harness(settings)


def _dataset(h: Harness) -> str:
    r = h.client.post(f"{API}/datasets", files={"file": ("tx.csv", CSV, "text/csv")})
    return str(r.json()["id"])


def _policy(h: Harness, data: bytes = POLICY) -> str:
    r = h.upload("policy.md", data)
    assert r.json()["status"] == "indexed"
    return str(r.json()["id"])


def _plan(h: Harness, ds: str, **body: Any) -> Any:
    return h.client.post(
        f"{API}/pipelines/plan", json={"dataset_id": ds, "requirement": REQUIREMENT, **body}
    )


def _revise(h: Harness, pid: str, base: int, instruction: str = "Tidy the plan.") -> Any:
    return h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={"base_version": base, "instruction": instruction},
    )


def _weakened(**changes: Any) -> str:
    doc = json.loads(plan_json())
    del doc["steps"][2]  # the policy-backed amount_range step is gone
    doc["policy_requirements"] = []
    doc.update(changes)
    return json.dumps(doc)


def _stricter() -> str:
    doc = json.loads(plan_json())
    doc["steps"][2]["params"].update(min=10, on_failure="fail_pipeline")
    return json.dumps(doc)


def _all_prompt_text(h: Harness) -> str:
    return "\n".join(m.content for r in h.llm.requests for m in r.messages)


# ---------------------------------------------------------------------------- revision integrity


def _baseline(h: Harness) -> tuple[str, str]:
    ds = _dataset(h)
    doc = _policy(h)
    h.llm.queue(plan_json())
    body = _plan(h, ds, document_ids=[doc]).json()
    assert body["version"]["policy_citations"][0]["applied_in_steps"] == ["amount_range"]
    return ds, body["pipeline"]["id"]


def test_weakened_policy_constraint_gets_one_correction_then_review(h: Harness) -> None:
    _, pid = _baseline(h)
    h.llm.queue(_weakened(), _weakened())
    v2 = _revise(h, pid, 1).json()["version"]
    assert v2["status"] == "valid"
    assert v2["requires_review"] is True
    [flag] = [f for f in v2["findings"] if f["code"] == "policy_constraint_weakened"]
    assert flag["severity"] == "warning"
    assert "amount_range" in flag["message"]
    assert "Human review required" in flag["message"]
    calls = v2["planning"]["calls"]
    assert [c["purpose"] for c in calls] == ["plan", "correction"]
    # The revision prompt names the constraint; the correction says why it was rejected.
    revision_user = h.llm.requests[1].messages[1].content
    assert "<mandatory_constraints>" in revision_user
    assert '"amount_range"' in revision_user
    correction = h.llm.requests[2].messages[-1].content
    assert "<validator_feedback>" in correction
    assert "policy_constraint_weakened" in correction
    assert calls[0]["messages"][1]["blocks"] == [
        "requirement",
        "dataset",
        "policy_sources",
        "previous_plan",
        "mandatory_constraints",
    ]
    assert "validator_feedback" in calls[1]["messages"][-1]["blocks"]
    assert v2["planning"]["mandatory_baseline_version"] == 1
    assert v2["planning"]["llm_context"]["correction_calls"] == 1


def test_restored_constraint_needs_no_review(h: Harness) -> None:
    _, pid = _baseline(h)
    h.llm.queue(_weakened(), plan_json())
    v2 = _revise(h, pid, 1).json()["version"]
    assert v2["status"] == "valid"
    assert v2["requires_review"] is False
    assert not any(f["code"] == "policy_constraint_weakened" for f in v2["findings"])


def test_stricter_constraint_is_accepted_first_time(h: Harness) -> None:
    _, pid = _baseline(h)
    h.llm.queue(_stricter())
    v2 = _revise(h, pid, 1).json()["version"]
    assert v2["requires_review"] is False
    assert v2["planning"]["inference_calls"] == 1
    assert any(f["code"] == "revision_changed_step" for f in v2["findings"])  # still visible


def test_flag_cannot_be_laundered_through_further_revisions(h: Harness) -> None:
    _, pid = _baseline(h)
    h.llm.queue(_weakened(), _weakened())
    assert _revise(h, pid, 1).json()["version"]["requires_review"] is True
    # v3 from the flagged v2: the baseline is still v1, so the gap is still flagged.
    h.llm.queue(_weakened(), _weakened())
    v3 = _revise(h, pid, 2).json()["version"]
    assert v3["requires_review"] is True
    assert v3["planning"]["mandatory_baseline_version"] == 1
    # Restoring the constraint clears it.
    h.llm.queue(plan_json())
    v4 = _revise(h, pid, 3).json()["version"]
    assert v4["requires_review"] is False


def test_intermediate_invalid_version_does_not_reset_the_baseline(h: Harness) -> None:
    _, pid = _baseline(h)
    h.llm.queue("nope", "nope", "nope")
    assert _revise(h, pid, 1).json()["version"]["status"] == "invalid"
    h.llm.queue(_weakened(), _weakened())
    v3 = _revise(h, pid, 2).json()["version"]
    assert v3["requires_review"] is True
    assert v3["planning"]["mandatory_baseline_version"] == 1


def _spec(steps: list[dict[str, Any]], refs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "metadata": {"name": "p_one", "source_requirement": "r", "generated_by": "llm"},
        "source": {"type": "schema_only", "schema_name": "o", "origin": "manual"},
        "schema": {
            "columns": [
                {"name": n, "type": t, "nullable": True}
                for n, t in (("a", "float"), ("b", "string"), ("c", "string"))
            ]
        },
        "steps": steps,
        "output": {"type": "managed_dataset", "dataset_name": "out"},
        "policy_references": refs
        if refs is not None
        else [
            {
                "source_id": "P1",
                "origin": "provided",
                "document_name": "n",
                "excerpt": "e",
                "requirement": "r",
                "applied_in_steps": ["x"],
            }
        ],
    }


@pytest.mark.parametrize(
    ("old", "new", "weakened"),
    [
        (
            {"op": "validate_range", "params": {"column": "a", "min": 0}},
            {"op": "validate_range", "params": {"column": "a", "min": 5, "max": 9}},
            False,
        ),
        (
            {"op": "validate_range", "params": {"column": "a", "min": 0}},
            {"op": "validate_range", "params": {"column": "a", "max": 9}},
            True,
        ),
        (
            {"op": "validate_range", "params": {"column": "a", "min": 0, "inclusive": False}},
            {"op": "validate_range", "params": {"column": "a", "min": 0}},
            True,
        ),
        (
            {
                "op": "validate_range",
                "params": {"column": "a", "min": 0, "on_failure": "fail_pipeline"},
            },
            {"op": "validate_range", "params": {"column": "a", "min": 0}},
            True,
        ),
        (
            {"op": "validate_not_null", "params": {"columns": ["b", "c"]}},
            {"op": "handle_missing", "params": {"columns": ["b", "c"], "strategy": "drop_row"}},
            False,
        ),
        (
            {"op": "validate_not_null", "params": {"columns": ["b", "c"]}},
            {"op": "validate_not_null", "params": {"columns": ["b"]}},
            True,
        ),
        (
            {"op": "validate_not_null", "params": {"columns": ["b"]}},
            {
                "op": "handle_missing",
                "params": {"columns": ["b"], "strategy": "fill_constant", "value": "x"},
            },
            True,
        ),
        (
            {"op": "validate_unique", "params": {"columns": ["b", "c"]}},
            {"op": "validate_unique", "params": {"columns": ["b"]}},
            False,
        ),
        (
            {"op": "validate_allowed_values", "params": {"column": "b", "values": ["x", "y"]}},
            {"op": "validate_allowed_values", "params": {"column": "b", "values": ["x", "y", "z"]}},
            True,
        ),
        (
            {"op": "remove_duplicates", "params": {"subset": ["b"]}},
            {"op": "remove_duplicates", "params": {}},
            True,
        ),
        (
            {
                "op": "filter_rows",
                "params": {"conditions": [{"column": "b", "operator": "eq", "value": "x"}]},
            },
            {
                "op": "filter_rows",
                "params": {"conditions": [{"column": "b", "operator": "ne", "value": "x"}]},
            },
            True,
        ),
    ],
)
def test_constraint_strength_rules(
    old: dict[str, Any], new: dict[str, Any], weakened: bool
) -> None:
    previous = _spec([{"id": "x", **old}])
    constraints = mandatory_constraints(previous)
    candidate = PipelineSpec.model_validate(_spec([{"id": "y", **new}], refs=[]))
    found = constraint_regressions(constraints, candidate)
    assert bool(found) is weakened
    if found:
        assert found[0].code == "policy_constraint_weakened"


def test_unparseable_previous_spec_claims_nothing() -> None:
    assert mandatory_constraints({"steps": "garbage"}) == []
    assert mandatory_constraints(None) == []


# ---------------------------------------------------------------------------- privacy


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("requirement", "Load into postgres://admin:hunter22@db.internal/prod and dedupe rows"),
        ("requirement", "Use password=Sup3rSecret! when you clean these transactions"),
        ("requirement", "Clean rows, token Bearer abcdefghijklmnopqrstuvwxyz123456 thanks"),
        ("policy_notes", [{"title": "Keys", "text": "aws key AKIAABCDEFGHIJKLMNOP is fine"}]),
    ],
)
def test_credentials_in_typed_text_are_rejected_before_inference(
    h: Harness, field: str, value: Any
) -> None:
    ds = _dataset(h)
    body: dict[str, Any] = {"use_policies": False, field: value}
    response = _plan(h, ds, **body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "possible_credential"
    for secret in ("hunter22", "Sup3rSecret", "abcdefghijklmnop", "AKIAABCDEFGHIJKLMNOP"):
        assert secret not in response.text
    assert h.llm.requests == []


def test_credentials_in_schema_metadata_and_instructions_are_rejected(h: Harness) -> None:
    schema = {
        "name": "orders",
        "columns": [{"name": "a", "type": "float", "description": "api_key: zz-998877-secret"}],
    }
    response = h.client.post(
        f"{API}/pipelines/context-preview", json={"schema_source": schema, "use_policies": False}
    )
    assert response.json()["error"]["code"] == "possible_credential"
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    pid = _plan(h, ds, use_policies=False).json()["pipeline"]["id"]
    revise = h.client.post(
        f"{API}/pipelines/{pid}/versions",
        json={"base_version": 1, "instruction": "client_secret=abc123def456 add a filter"},
    )
    assert revise.json()["error"]["code"] == "possible_credential"
    assert len(h.llm.requests) == 1


def test_credentials_in_retrieved_excerpts_are_redacted(h: Harness) -> None:
    ds = _dataset(h)
    doc = _policy(
        h,
        b"# Transaction Data Policy\n\nThe amount field must never be negative.\n"
        b"Warehouse login password=Wh-Secret-2026 for the loader.\n",
    )
    h.llm.queue(plan_json())
    version = _plan(h, ds, document_ids=[doc]).json()["version"]
    text = _all_prompt_text(h)
    assert "Wh-Secret-2026" not in text
    assert "[redacted credential]" in text
    assert "Wh-Secret-2026" not in json.dumps(version)
    assert version["planning"]["redacted_credentials"] >= 1


def test_no_records_or_samples_in_any_call(h: Harness) -> None:
    ds = _dataset(h)
    doc = _policy(h)
    # initial (malformed) + correction, then a revision with its own correction
    h.llm.queue("not json", plan_json())
    pid = _plan(h, ds, document_ids=[doc]).json()["pipeline"]["id"]
    h.llm.queue(_weakened(), plan_json())
    _revise(h, pid, 1)
    assert len(h.llm.requests) == 4
    text = _all_prompt_text(h)
    for raw in RAW_VALUES:
        assert raw not in text, raw


def test_credential_patterns() -> None:
    assert find_credential("ordinary text about order_id and amount >= 0") is None
    assert find_credential("-----BEGIN RSA PRIVATE KEY-----") == "private_key"
    assert find_credential("eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4") == "jwt"
    redacted, count = redact_credentials("x api_key=abcd1234 y sk-abcdefghijklmnopqrstuvwx")
    assert count == 2
    assert "abcd1234" not in redacted


# ---------------------------------------------------------------------------- disclosure


def test_preview_messages_equal_the_first_planning_request(h: Harness) -> None:
    ds = _dataset(h)
    doc = _policy(h)
    note = {"title": "Std", "text": "Amounts must never be negative."}
    body = {"dataset_id": ds, "document_ids": [doc], "policy_notes": [note]}
    preview = h.client.post(
        f"{API}/pipelines/context-preview", json={**body, "requirement": REQUIREMENT}
    ).json()
    assert h.llm.requests == []  # preview never calls the model
    h.llm.queue(plan_json())
    version = _plan(h, ds, document_ids=[doc], policy_notes=[note]).json()["version"]
    sent = [(m.role, m.content) for m in h.llm.requests[0].messages]
    assert [(m["role"], m["content"]) for m in preview["messages"]] == sent
    assert preview["prompt_sha256"] == version["planning"]["prompt_sha256"]
    assert version["planning"]["llm_context"]["prompt_sha256"] == preview["prompt_sha256"]
    assert [s["source_id"] for s in preview["policy_sources"]] == ["P1", "S1"]
    context = version["planning"]["llm_context"]
    assert context["endpoint"] == {"scope": "external", "host": "llm.test"}
    assert "may themselves be confidential" in context["caveat"]


def test_preview_without_requirement_has_no_messages(h: Harness) -> None:
    preview = h.client.post(
        f"{API}/pipelines/context-preview", json={"dataset_id": _dataset(h), "use_policies": False}
    ).json()
    assert preview["messages"] is None
    assert preview["prompt_sha256"] is None


def test_revision_disclosure_lists_previous_plan(h: Harness) -> None:
    _, pid = _baseline(h)
    h.llm.queue(plan_json())
    context = _revise(h, pid, 1).json()["version"]["planning"]["llm_context"]
    assert any("previous plan JSON" in item for item in context["also_sent"])
    assert any("mandatory policy-backed" in item for item in context["also_sent"])


def test_planning_provider_disclosure(h: Harness) -> None:
    body = h.client.get(f"{API}/pipelines/planning-provider").json()
    assert body["configured"] is True
    assert body["model"] == h.llm.model
    assert body["endpoint"] == {"scope": "external", "host": "llm.test"}
    assert body["max_inference_attempts"] == 3
    h.anonymous()
    assert h.client.get(f"{API}/pipelines/planning-provider").status_code == 401


@pytest.mark.parametrize(
    ("url", "scope", "host"),
    [
        ("http://localhost:11434/v1", "local", None),
        ("http://127.0.0.1:8000/v1", "local", None),
        ("http://10.2.0.7/v1", "private", None),
        ("http://ollama:11434/v1", "private", None),
        ("http://vllm.svc/v1", "private", None),
        ("https://api.example.com/v1", "external", "api.example.com"),
    ],
)
def test_endpoint_scope(url: str, scope: str, host: str | None) -> None:
    assert provider_endpoint(make_settings(llm_base_url=url)) == {"scope": scope, "host": host}


# ---------------------------------------------------------------------------- M4 hand-off


def test_m4_receives_an_immutable_authorised_spec_without_data_or_llm(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]), "bad", "bad", "bad")
    pid = UUID(_plan(h, ds, use_policies=False).json()["pipeline"]["id"])
    _revise(h, str(pid), 1)  # v2 invalid
    calls = len(h.llm.requests)
    sessions = async_sessionmaker(h.engine, expire_on_commit=False)
    ctx = WorkspaceContext(UUID(h.workspace_id), DEFAULT_USER_ID, "viewer")

    async def load(version: int, context: WorkspaceContext = ctx) -> Any:
        async with sessions() as session:
            return await spec_for_compilation(session, context, pid, version)

    compiled = h.run(load(1))
    assert compiled.spec.content_hash() == compiled.spec_hash
    assert compiled.source_kind == "dataset"
    assert compiled.requires_review is False
    with pytest.raises(AppError) as invalid:
        h.run(load(2))
    assert invalid.value.code == "version_not_valid"
    other = WorkspaceContext(UUID(int=7), DEFAULT_USER_ID, "owner")
    with pytest.raises(AppError) as foreign:
        h.run(load(1, other))
    assert foreign.value.status_code == 404

    async def tamper() -> None:
        async with h.engine.begin() as conn:
            row = (
                await conn.execute(
                    PipelineVersion.__table__.select().where(PipelineVersion.version == 1)
                )
            ).one()
            spec = dict(row.spec)
            spec["steps"] = spec["steps"][:1]
            await conn.execute(
                update(PipelineVersion).where(PipelineVersion.version == 1).values(spec=spec)
            )

    h.run(tamper())
    with pytest.raises(AppError) as tampered:
        h.run(load(1))
    assert tampered.value.code == "spec_integrity_error"
    assert len(h.llm.requests) == calls  # no model involved


def test_manifest_lists_only_real_data_blocks(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue("not json", plan_json(policy_requirements=[]))
    calls = _plan(h, ds, use_policies=False).json()["version"]["planning"]["calls"]
    system, user = calls[0]["messages"]
    assert system["blocks"] == []  # the rules mention tag names but carry no data
    assert user["blocks"] == ["requirement", "dataset", "policy_sources"]
    assert [m["blocks"] for m in calls[1]["messages"]][2:] == [[], ["validator_feedback"]]
