"""External AI consent (M8): retrieval-only by default with an external provider, explicit and
revocable opt-in by owners/admins, server-side gating of planning with policy content, and the
deployment-wide daily AI cap."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from app.models.identity import Workspace, WorkspaceMember
from tests.auth_helpers import DEFAULT_USER_ID
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_knowledge_api import POLICY_MD, QUESTION
from tests.knowledge.test_pipelines_api import CSV, REQUIREMENT, plan_json

API = "/api/v1"


def _settings(tmp_path: Path, **kw: Any) -> Any:
    values: dict[str, Any] = {
        "storage_dir": tmp_path / "storage",
        "chroma_persist_dir": tmp_path / "chroma",
        "rag_min_similarity": 0.2,
        "chunk_size_tokens": 60,
        "chunk_overlap_tokens": 10,
        "chunk_min_tokens": 5,
        "llm_base_url": "http://llm.test/v1",
        "llm_external": True,
        "llm_provider_label": "Groq",
    }
    values.update(kw)
    return make_settings(**values)


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    yield from build_harness(_settings(tmp_path))


def _consent(h: Harness, enabled: bool) -> Any:
    return h.client.put(f"{API}/workspace/ai-consent", json={"enabled": enabled})


def _ask(h: Harness) -> Any:
    return h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})


def test_external_provider_is_retrieval_only_until_opt_in(h: Harness) -> None:
    h.upload("policy.md", POLICY_MD)
    state = h.client.get(f"{API}/workspace/ai-consent").json()
    assert state["external_provider"] is True
    assert state["provider_label"] == "Groq"
    assert state["enabled"] is False
    assert state["can_change"] is True

    off = _ask(h)
    assert off.status_code == 200, off.text
    body = off.json()
    assert body["status"] == "retrieval_only"
    assert body["model"] is None
    assert body["citations"]  # the matching passages, citable
    assert h.llm.requests == []  # nothing sent to the provider

    on = _consent(h, True).json()
    assert on["enabled"] is True
    assert on["consented_at"]
    h.llm.queue("Validate positive amounts [S1].")
    answered = _ask(h).json()
    assert answered["status"] == "answered"
    assert len(h.llm.requests) == 1

    assert _consent(h, False).json()["enabled"] is False  # revocable, effective at once
    assert _ask(h).json()["status"] == "retrieval_only"
    assert len(h.llm.requests) == 1


def test_planning_with_policy_content_requires_consent(h: Harness) -> None:
    ds = h.client.post(f"{API}/datasets", files={"file": ("tx.csv", CSV, "text/csv")}).json()["id"]
    refused = h.client.post(
        f"{API}/pipelines/plan",
        json={"dataset_id": ds, "requirement": REQUIREMENT, "use_policies": True},
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "external_ai_consent_required"
    notes = h.client.post(
        f"{API}/pipelines/plan",
        json={
            "dataset_id": ds,
            "requirement": REQUIREMENT,
            "use_policies": False,
            "policy_notes": [{"title": "Rule", "text": "Amounts are never negative."}],
        },
    )
    assert notes.json()["error"]["code"] == "external_ai_consent_required"
    assert h.llm.requests == []

    # Schema-only planning context (no policy content) still works without consent.
    h.llm.queue(plan_json(policy_requirements=[]))
    plain = h.client.post(
        f"{API}/pipelines/plan",
        json={"dataset_id": ds, "requirement": REQUIREMENT, "use_policies": False},
    )
    assert plain.status_code in (200, 201), plain.text


def test_only_owners_and_admins_change_consent(h: Harness) -> None:
    async def demote() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(
                update(WorkspaceMember)
                .where(WorkspaceMember.user_id == DEFAULT_USER_ID)
                .values(role="member")
            )

    h.run(demote())
    response = _consent(h, True)
    assert response.status_code == 403
    assert h.client.get(f"{API}/workspace/ai-consent").json()["can_change"] is False


def test_local_model_needs_no_consent(tmp_path: Path) -> None:
    for h in build_harness(_settings(tmp_path, llm_external=False)):
        state = h.client.get(f"{API}/workspace/ai-consent").json()
        assert state["external_provider"] is False
        assert state["enabled"] is True
        assert _consent(h, True).json()["error"]["code"] == "consent_not_applicable"
        h.upload("policy.md", POLICY_MD)
        h.llm.queue("Validate positive amounts [S1].")
        assert _ask(h).json()["status"] == "answered"


def test_global_daily_ai_cap(tmp_path: Path) -> None:
    for h in build_harness(_settings(tmp_path, global_ai_requests_per_day=1)):
        h.upload("policy.md", POLICY_MD)
        _consent(h, True)
        h.llm.queue("Validate positive amounts [S1].", "unused")
        assert _ask(h).json()["status"] == "answered"
        capped = _ask(h)
        assert capped.status_code == 503
        assert capped.json()["error"]["code"] == "ai_capacity_reached"


def test_no_document_content_mode_is_always_retrieval_only(tmp_path: Path) -> None:
    """LLM_DOCUMENT_CONTENT_ALLOWED=false (e.g. a free Gemini tier): consent cannot be turned on,
    a consent stored earlier is ignored, answers never call the model, policy content is refused,
    and plain schema planning still works."""
    settings = _settings(
        tmp_path, llm_document_content_allowed=False, llm_provider_label="Google Gemini"
    )
    for h in build_harness(settings):

        async def stale_consent() -> None:
            async with h.engine.begin() as conn:
                now = datetime.now(UTC)
                await conn.execute(update(Workspace).values(external_ai_consent_at=now))

        h.run(stale_consent())
        state = h.client.get(f"{API}/workspace/ai-consent").json()
        assert state["consent_available"] is False
        assert state["enabled"] is False
        assert state["consented_at"] is None
        assert state["can_change"] is False
        refused = _consent(h, True)
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "consent_unavailable"

        h.upload("policy.md", POLICY_MD)
        answer = _ask(h).json()
        assert answer["status"] == "retrieval_only"
        assert answer["citations"]

        ds = h.client.post(f"{API}/datasets", files={"file": ("tx.csv", CSV, "text/csv")}).json()
        for body in (
            {"use_policies": True},
            {"use_policies": False, "policy_notes": [{"title": "R", "text": "No negatives."}]},
        ):
            r = h.client.post(
                f"{API}/pipelines/plan",
                json={"dataset_id": ds["id"], "requirement": REQUIREMENT, **body},
            )
            assert r.status_code == 403
            assert r.json()["error"]["code"] == "policy_content_not_allowed"
        assert h.llm.requests == []

        h.llm.queue(plan_json(policy_requirements=[]))
        plain = h.client.post(
            f"{API}/pipelines/plan",
            json={"dataset_id": ds["id"], "requirement": REQUIREMENT, "use_policies": False},
        )
        assert plain.status_code in (200, 201), plain.text
        [sent] = h.llm.requests
        prompt = " ".join(m.content for m in sent.messages)
        assert "<policy_sources>\n(none)\n</policy_sources>" in prompt
