"""Workspace quotas, AI usage metering and the usage endpoint (Milestone 2.5C)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from app.knowledge.types import ChatRequest, ChatResult, LLMError
from app.models.knowledge import DocumentChunk, KnowledgeDocument
from app.models.usage import LLMUsageEvent
from tests.auth_helpers import DEFAULT_EMAIL, DEFAULT_USER_ID, DEFAULT_WORKSPACE_ID
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness

API = "/api/v1"
DOC = b"# Treasury\n\nWire transfers above the threshold require dual approval by finance.\n"
QUESTION = "What approval do wire transfers above the threshold require?"


def harness_with(tmp_path: Path, **overrides: Any) -> Iterator[Harness]:
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.2,
        chunk_size_tokens=60,
        chunk_overlap_tokens=10,
        chunk_min_tokens=5,
        llm_base_url="http://llm.test/v1",
        **overrides,
    )
    yield from build_harness(settings)


def _doc(n: int) -> bytes:
    return f"# Doc {n}\n\nUnique content number {n} about ledger reconciliation.\n".encode()


def _events(h: Harness) -> list[LLMUsageEvent]:
    async def run() -> list[LLMUsageEvent]:
        async with h.engine.connect() as conn:
            rows = await conn.execute(select(LLMUsageEvent).order_by(LLMUsageEvent.created_at))
            return list(rows.all())  # type: ignore[arg-type]

    return h.run(run())  # type: ignore[no-any-return]


def _exec(h: Harness, stmt: Any) -> None:
    async def run() -> None:
        async with h.engine.begin() as conn:
            await conn.execute(stmt)

    h.run(run())


def _stored_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file() and "tmp" not in p.parts]


# ---------------------------------------------------------------------------- counts/storage


def test_document_count_quota_and_release_on_delete(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_max_documents=2):
        first = h.upload("a.md", _doc(1)).json()
        assert h.upload("b.md", _doc(2)).status_code == 202
        blocked = h.upload("c.md", _doc(3))
        assert blocked.status_code == 403
        error = blocked.json()["error"]
        assert error["code"] == "quota_exceeded"
        assert error["details"][0]["field"] == "documents_count"
        assert "limit of 2 documents" in error["message"]
        # Nothing was stored for the rejected upload.
        assert len(_stored_files(h.settings.storage_dir / "ws")) == 2
        assert h.client.delete(f"{API}/documents/{first['id']}").status_code == 204
        assert h.upload("c.md", _doc(3)).status_code == 202


def test_dataset_count_quota(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_max_datasets=1):
        csv = {"file": ("a.csv", b"a,b\n1,2\n", "text/csv")}
        assert h.client.post(f"{API}/datasets", files=csv).status_code == 201
        blocked = h.client.post(f"{API}/datasets", files={"file": ("b.csv", b"x\n1\n", "text/csv")})
        assert blocked.status_code == 403
        assert blocked.json()["error"]["details"][0]["field"] == "datasets_count"


def test_storage_quota_caps_stream_and_leaves_nothing_behind(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_max_storage_bytes=300):
        assert h.upload("a.md", b"# A\n\n" + b"alpha " * 30).status_code == 202  # 185 bytes
        too_big = h.upload("b.md", b"# B\n\n" + b"bravo " * 30)  # would total ~370 bytes
        assert too_big.status_code == 403
        assert too_big.json()["error"]["details"][0]["field"] == "storage_bytes"
        csv = h.client.post(
            f"{API}/datasets", files={"file": ("d.csv", b"v\n" + b"1\n" * 100, "text/csv")}
        )
        assert csv.status_code == 403
        assert csv.json()["error"]["code"] == "quota_exceeded"
        assert len(_stored_files(h.settings.storage_dir / "ws")) == 1
        tmp = h.settings.storage_dir / "tmp"
        assert not tmp.exists() or not list(tmp.iterdir())
        usage = h.client.get(f"{API}/workspace/usage").json()
        assert usage["storage_bytes"] == {"used": 185, "limit": 300}


def test_per_file_limit_still_413(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, document_max_bytes=1024):
        response = h.upload("big.md", b"# Big\n\n" + b"x" * 2000)
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"


def test_chunk_quota_fails_indexing_without_partial_state(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_max_chunks=3):
        small = h.upload("small.md", DOC).json()
        assert small["status"] == "indexed"
        used = small["chunk_count"]
        big = h.upload("big.md", b"# Big\n\n" + b"\n\n".join(_doc(i) * 6 for i in range(8)))
        body = big.json()
        assert body["status"] == "failed"
        assert body["error_code"] == "chunk_quota_exceeded"
        assert "indexed-chunk limit" in body["error_message"]
        assert h.vectors.count_document(h.workspace_id, body["id"]) == 0

        async def chunks() -> int:
            async with h.engine.connect() as conn:
                return int(
                    (await conn.execute(select(func.count()).select_from(DocumentChunk))).scalar()
                    or 0
                )

        assert h.run(chunks()) == used
        # Re-indexing an existing document does not count its own chunks twice.
        again = h.client.post(f"{API}/documents/{small['id']}/reindex")
        assert again.status_code == 202
        assert again.json()["status"] == "indexed"


def test_concurrent_ingestion_limit(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_max_concurrent_ingestion=1):
        doc = h.upload("a.md", DOC).json()
        _exec(h, update(KnowledgeDocument).values(status="indexing"))
        blocked = h.upload("b.md", _doc(2))
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "too_many_concurrent_operations"
        assert blocked.headers["retry-after"]
        _exec(h, update(KnowledgeDocument).values(status="indexed"))
        other = h.upload("b.md", _doc(2)).json()
        _exec(
            h,
            update(KnowledgeDocument)
            .where(KnowledgeDocument.id == UUID(other["id"]))
            .values(status="indexing"),
        )
        reindex = h.client.post(f"{API}/documents/{doc['id']}/reindex")
        assert reindex.status_code == 429


# ---------------------------------------------------------------------------- AI metering


def test_successful_query_is_metered_with_reported_tokens(tmp_path: Path) -> None:
    for h in harness_with(tmp_path):
        h.upload("t.md", DOC)
        h.llm.queue("Dual approval by finance is required [S1].")
        answer = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION}).json()
        assert answer["status"] == "answered"
        [event] = _events(h)
        assert event.status == "succeeded"
        assert event.workspace_id == DEFAULT_WORKSPACE_ID
        assert event.user_id == DEFAULT_USER_ID
        assert event.operation == "knowledge_query"
        assert event.provider == "openai_compatible"
        assert event.model == "test-llm"
        assert event.token_source == "reported"
        assert event.prompt_tokens == answer["usage"]["prompt_tokens"]
        assert event.completion_tokens == answer["usage"]["completion_tokens"]
        assert event.reserved_tokens == 0
        assert event.duration_ms is not None
        assert event.completed_at is not None
        usage = h.client.get(f"{API}/workspace/usage").json()["ai"]
        assert usage["requests_today"]["used"] == 1
        total = answer["usage"]["prompt_tokens"] + answer["usage"]["completion_tokens"]
        assert usage["tokens_this_month"]["used"] == total
        assert usage["requests_without_token_counts"] == 0
        assert usage["in_flight"]["used"] == 0


def test_no_llm_call_means_no_usage_event(tmp_path: Path) -> None:
    for h in harness_with(tmp_path):
        body = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION}).json()
        assert body["status"] == "insufficient_context"
        assert _events(h) == []


def test_failed_llm_call_is_recorded_and_releases_reservation(tmp_path: Path) -> None:
    for h in harness_with(tmp_path):
        h.upload("t.md", DOC)
        h.llm.queue(LLMError("llm_unavailable"))
        response = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
        assert response.status_code == 503
        [event] = _events(h)
        assert event.status == "failed"
        assert event.error_code == "llm_unavailable"
        assert event.token_source == "unavailable"
        assert event.prompt_tokens is None
        assert event.reserved_tokens == 0


def test_provider_without_usage_is_unavailable_not_estimated(tmp_path: Path) -> None:
    class NoUsage:
        model = "silent-model"
        provider_name = "custom_provider"

        async def complete(self, request: ChatRequest) -> ChatResult:
            return ChatResult(
                content="Dual approval is required [S1].", model="silent-model", latency_ms=1.0
            )

        async def health_check(self) -> None:
            return None

    for h in harness_with(tmp_path):
        h.upload("t.md", DOC)
        h.runtime.llm = NoUsage()  # type: ignore[assignment]
        assert (
            h.client.post(f"{API}/knowledge/query", json={"question": QUESTION}).status_code == 200
        )
        [event] = _events(h)
        assert (event.provider, event.token_source) == ("custom_provider", "unavailable")
        assert event.prompt_tokens is None
        assert event.completion_tokens is None
        ai = h.client.get(f"{API}/workspace/usage").json()["ai"]
        assert ai["tokens_this_month"]["used"] == 0
        assert ai["requests_without_token_counts"] == 1


def test_daily_ai_request_quota(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_ai_requests_per_day=1):
        h.upload("t.md", DOC)
        h.llm.queue("Dual approval [S1].")
        assert (
            h.client.post(f"{API}/knowledge/query", json={"question": QUESTION}).status_code == 200
        )
        blocked = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
        assert blocked.status_code == 403
        assert blocked.json()["error"]["details"][0]["field"] == "ai_requests"
        assert len(h.llm.requests) == 1  # the provider was never contacted for the 2nd


def test_token_quota_reserves_before_calling_provider(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_ai_tokens_per_month=100, llm_max_tokens=200):
        h.upload("t.md", DOC)
        blocked = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
        assert blocked.status_code == 403
        assert blocked.json()["error"]["details"][0]["field"] == "ai_tokens"
        assert h.llm.requests == []
        assert _events(h) == []


def test_concurrent_ai_limit_and_stale_reservation_expiry(tmp_path: Path) -> None:
    for h in harness_with(tmp_path, quota_max_concurrent_ai=1):
        h.upload("t.md", DOC)
        pending = LLMUsageEvent(
            workspace_id=DEFAULT_WORKSPACE_ID,
            operation="knowledge_query",
            provider="openai_compatible",
            model="m",
            status="pending",
            reserved_tokens=800,
        )

        async def add() -> None:
            async with h.engine.begin() as conn:
                await conn.execute(
                    LLMUsageEvent.__table__.insert().values(
                        id=pending.id,
                        workspace_id=pending.workspace_id,
                        operation=pending.operation,
                        provider=pending.provider,
                        model=pending.model,
                        status="pending",
                        reserved_tokens=800,
                        created_at=datetime.now(UTC),
                    )
                )

        h.run(add())
        busy = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
        assert busy.status_code == 429
        assert busy.json()["error"]["code"] == "too_many_concurrent_operations"
        # A reservation older than the longest possible provider call is abandoned.
        _exec(
            h,
            update(LLMUsageEvent).values(created_at=datetime.now(UTC) - timedelta(hours=2)),
        )
        h.llm.queue("Dual approval [S1].")
        ok = h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
        assert ok.status_code == 200
        statuses = sorted(e.status for e in _events(h))
        assert statuses == ["abandoned", "succeeded"]


# ---------------------------------------------------------------------------- isolation


def test_usage_is_workspace_isolated(tmp_path: Path) -> None:
    for h in harness_with(tmp_path):
        h.upload("t.md", DOC)
        h.llm.queue("Dual approval [S1].")
        h.client.post(f"{API}/knowledge/query", json={"question": QUESTION})
        h.client.post(f"{API}/datasets", files={"file": ("a.csv", b"a\n1\n", "text/csv")})
        mine = h.client.get(f"{API}/workspace/usage").json()
        assert mine["documents"]["used"] == 1
        assert mine["datasets"]["used"] == 1
        assert mine["ai"]["requests_today"]["used"] == 1

        h.as_user("bob@example.com")
        theirs = h.client.get(f"{API}/workspace/usage").json()
        assert theirs["workspace_id"] != mine["workspace_id"]
        assert theirs["storage_bytes"]["used"] == 0
        assert theirs["documents"]["used"] == theirs["datasets"]["used"] == 0
        assert theirs["indexed_chunks"]["used"] == 0
        assert theirs["ai"]["requests_today"]["used"] == 0
        assert theirs["ai"]["tokens_this_month"]["used"] == 0
        foreign = h.client.get(
            f"{API}/workspace/usage", headers={"X-Workspace-Id": mine["workspace_id"]}
        )
        assert foreign.status_code == 404
        h.as_user(DEFAULT_EMAIL)


def test_usage_requires_authentication(tmp_path: Path) -> None:
    for h in harness_with(tmp_path):
        h.anonymous()
        assert h.client.get(f"{API}/workspace/usage").status_code == 401


@pytest.mark.parametrize("bucket", ["upload", "ai", "reindex", "api"])
def test_usage_reports_configured_rate_limits(tmp_path: Path, bucket: str) -> None:
    for h in harness_with(tmp_path):
        limits = {
            r["bucket"]: r for r in h.client.get(f"{API}/workspace/usage").json()["rate_limits"]
        }
        assert limits[bucket]["limit"] == getattr(h.settings, f"rate_limit_{bucket}_per_user")
