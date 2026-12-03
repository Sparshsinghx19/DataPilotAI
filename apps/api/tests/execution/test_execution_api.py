"""M6 execution: approval gate, binding, queueing, worker lifecycle, results and isolation.

Unit level: SQLite, the scripted LLM and the process sandbox (real generated code, no Docker).
Docker isolation is verified separately (``test_sandbox_docker.py``, integration marker).
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update

from app.db.postgres import create_session_factory
from app.execution import queue as exec_queue
from app.execution import worker
from app.execution.sandbox import InputResult, ProcessSandbox, SandboxRun, SandboxUnavailable
from app.models.artifact import PipelineArtifact
from app.models.dataset import Dataset
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.identity import WorkspaceMember
from tests.auth_helpers import DEFAULT_EMAIL
from tests.conftest import make_settings
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_pipelines_api import CSV, _dataset, _plan, plan_json
from tests.knowledge.test_pipelines_schema_only import SCHEMA

API = "/api/v1"


@pytest.fixture
def h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    sent: list[UUID] = []
    monkeypatch.setattr(exec_queue, "enqueue", lambda _s, i, connection=None: sent.append(i))
    settings = make_settings(
        storage_dir=tmp_path / "s",
        chroma_persist_dir=tmp_path / "c",
        rag_min_similarity=0.0,
        llm_base_url="http://llm.test/v1",
        execution_heartbeat_seconds=1,
    )
    for harness in build_harness(settings):
        harness.sent = sent  # type: ignore[attr-defined]
        yield harness


def ctx(h: Harness, sandbox: Any = None) -> worker.Context:
    return worker.Context(
        settings=h.settings,
        sessions=create_session_factory(h.engine),
        storage=h.runtime.storage.objects,
        sandbox=sandbox or ProcessSandbox(),
        worker_id="test-worker",
    )


def _ready(h: Harness) -> tuple[str, str]:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    r = _plan(h, ds, use_policies=False)
    assert r.json()["version"]["status"] == "valid", r.text
    pid = str(r.json()["pipeline"]["id"])
    v = h.client.post(f"{API}/pipelines/{pid}/versions/1/validation")
    assert v.json()["outcome"] == "ready_for_approval", v.text
    return pid, ds


def _approve(h: Harness, pid: str, ds: str, target: str = "pandas", version: int = 1) -> Any:
    return h.client.post(
        f"{API}/pipelines/{pid}/versions/{version}/approvals",
        json={"target": target, "dataset_id": ds, "confirm": True},
    )


def _execute(h: Harness, approval_id: str, key: str | None = None) -> Any:
    headers = {"Idempotency-Key": key} if key else {}
    return h.client.post(f"{API}/executions", json={"approval_id": approval_id}, headers=headers)


def _db(h: Harness, fn: Any) -> Any:
    async def go() -> Any:
        async with h.engine.begin() as conn:
            return await fn(conn)

    return h.run(go())


def _run(h: Harness, execution_id: str, sandbox: Any = None) -> str:
    return h.run(worker.process(ctx(h, sandbox), UUID(execution_id)))  # type: ignore[no-any-return]


def _get(h: Harness, execution_id: str) -> Any:
    return h.client.get(f"{API}/executions/{execution_id}").json()


# ------------------------------------------------------------------------------ happy path


def test_approved_run_executes_publishes_and_saves_with_provenance(h: Harness) -> None:
    pid, ds = _ready(h)
    binding = h.client.post(f"{API}/pipelines/{pid}/versions/1/binding", json={"dataset_id": ds})
    assert binding.status_code == 200, binding.text
    assert binding.json()["compatible"], binding.text
    approval = _approve(h, pid, ds)
    assert approval.status_code == 201, approval.text
    a = approval.json()
    assert a["state"] == "valid"
    assert a["target"] == "pandas"
    assert a["failure_policy"]["mode"]
    assert a["limits"]["timeout_seconds"] > 0
    # what the workspace shows before approval is exactly what the approval binds
    shown = h.client.get(f"{API}/executions/capabilities").json()["limits"]
    assert {k: shown[k] for k in a["limits"]} == a["limits"]
    assert {"cpus", "memory_mb", "timeout_seconds", "pids", "approval_ttl_hours"} <= set(shown)
    calls = len(h.llm.requests)

    r = _execute(h, a["id"], key="run-key-0001")
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["status"] == "queued"
    assert h.sent == [UUID(run["id"])]
    again = _execute(h, a["id"], key="run-key-0001")
    assert again.status_code == 200
    assert again.json()["id"] == run["id"]

    assert _run(h, run["id"]) == "succeeded"
    done = _get(h, run["id"])
    m = done["metrics"]
    # CSV: 4 rows; the second t2 is a duplicate; nothing violates the amount rule afterwards.
    assert (m["input_rows"], m["output_rows"], m["rejected_rows"]) == (4, 3, 0)
    assert m["deduplicated_rows"] == 1
    assert m["filtered_rows"] == 0
    assert m["rows_reconciled"] is True
    assert m["llm_calls"] == 0
    assert done["has_output"]
    assert done["output_sha256"]
    assert len(h.llm.requests) == calls  # execution consumed no inference

    preview = h.client.get(f"{API}/executions/{run['id']}/output").json()
    assert preview["columns"] == ["transaction_id", "customer_id", "amount", "status"]
    assert [row[0] for row in preview["rows"]] == ["t1", "t2", "t4"]
    assert preview["rows"][1][1] == "UNKNOWN"
    download = h.client.get(f"{API}/executions/{run['id']}/output/download")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("text/csv")
    assert hashlib.sha256(download.content).hexdigest() == done["output_sha256"]
    rejected = h.client.get(f"{API}/executions/{run['id']}/rejected").json()
    assert rejected["total"] == 0
    logs = h.client.get(f"{API}/executions/{run['id']}/logs").json()
    assert [e["event"] for e in logs["items"]][:3] == ["queued", "preparing", "running"]

    saved = h.client.post(f"{API}/executions/{run['id']}/save-dataset", json={"name": "clean tx"})
    assert saved.status_code == 201, saved.text
    second = h.client.post(f"{API}/executions/{run['id']}/save-dataset", json={})
    assert second.status_code == 200
    assert second.json()["dataset_id"] == saved.json()["dataset_id"]
    new = h.client.get(f"{API}/datasets/{saved.json()['dataset_id']}").json()
    assert new["row_count"] == 3
    rows = _db(h, lambda c: c.execute(select(Dataset.id, Dataset.source_execution_id)))
    links = {str(i): str(e) if e else None for i, e in rows.all()}
    assert links[saved.json()["dataset_id"]] == run["id"]
    original = h.client.get(f"{API}/datasets/{ds}").json()
    assert original["checksum_sha256"] == hashlib.sha256(CSV).hexdigest()  # untouched
    assert _get(h, run["id"])["saved_dataset_id"] == saved.json()["dataset_id"]
    history = h.client.get(f"{API}/executions", params={"pipeline_id": pid}).json()
    assert history["total"] == 1
    assert history["items"][0]["id"] == run["id"]


def test_duplicate_delivery_runs_once(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    assert _run(h, run["id"]) == "succeeded"
    assert _run(h, run["id"]) == "succeeded"  # second delivery: not claimable, no re-run
    assert _get(h, run["id"])["attempts"] == 1


def test_capabilities_matrix_is_honest(h: Harness) -> None:
    caps = h.client.get(f"{API}/executions/capabilities").json()
    t = caps["targets"]
    assert t["pandas"]["managed_execution"] is True
    assert {k for k, v in t.items() if v["managed_execution"]} == {"pandas"}
    assert t["pyspark"]["runtime_verified"] is False
    assert caps["sandbox"]["isolation"] == "process"


# --------------------------------------------------------------------------- approval gate


def test_approval_requires_current_ready_report_and_supported_target(h: Harness) -> None:
    ds = _dataset(h)
    h.llm.queue(plan_json(policy_requirements=[]))
    pid = _plan(h, ds, use_policies=False).json()["pipeline"]["id"]
    r = _approve(h, pid, ds)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "not_ready_for_approval"
    h.client.post(f"{API}/pipelines/{pid}/versions/1/validation")
    r = _approve(h, pid, ds, target="sql")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "managed_execution_unsupported"
    r = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/approvals",
        json={"target": "pandas", "dataset_id": ds},
    )
    assert r.status_code == 422  # explicit confirmation is required
    r = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/approvals",
        json={"target": "pandas", "dataset_id": ds, "confirm": True, "image": "evil"},
    )
    assert r.status_code == 422  # no client-supplied runtime options


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("spec_hash", "0" * 64, "specification hash"),
        ("package_sha256", "1" * 64, "artifact"),
        ("validator_version", "0.9.0", "validator was upgraded"),
        ("compiler_version", "0.1.0", "compiler was upgraded"),
        ("report_sha256", "2" * 64, "integrity"),
        ("dataset_checksum", "3" * 64, "dataset changed"),
        ("policy_context_hash", "4" * 64, "policy context"),
    ],
)
def test_stale_or_mismatched_bindings_cannot_authorize_a_run(
    h: Harness, column: str, value: str, reason: str
) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    _db(h, lambda c: c.execute(update(PipelineApproval).values({column: value})))
    r = _execute(h, a["id"])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "approval_invalid"
    assert reason in r.json()["error"]["message"]
    assert h.client.get(f"{API}/approvals/{a['id']}").json()["state"] == "invalid"


def test_revoked_and_expired_approvals_cannot_authorize(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    r = h.client.post(f"{API}/approvals/{a['id']}/revoke", json={"reason": "wrong dataset"})
    assert r.json()["state"] == "revoked"
    assert _execute(h, a["id"]).status_code == 409
    b = _approve(h, pid, ds).json()
    _db(
        h,
        lambda c: c.execute(
            update(PipelineApproval)
            .where(PipelineApproval.id == UUID(b["id"]))
            .values(expires_at=PipelineApproval.created_at)
        ),
    )
    assert _execute(h, b["id"]).json()["error"]["code"] == "approval_invalid"


def test_revalidation_with_a_new_report_supersedes_the_approval(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    h.client.post(f"{API}/pipelines/{pid}/versions/1/validation", params={"refresh": True})
    r = _execute(h, a["id"])
    assert "no longer the current report" in r.json()["error"]["message"]


def test_worker_rechecks_and_refuses_after_membership_or_artifact_change(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    first = _execute(h, a["id"]).json()
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    assert _run(h, first["id"]) == "failed"
    body = _get(h, first["id"])
    assert body["failure_code"] == "approval_invalid"
    assert not body["has_output"]
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="owner")))

    second = _execute(h, a["id"]).json()
    storage = h.runtime.storage.objects
    key = _db(h, lambda c: c.execute(select(PipelineArtifact.package_key))).scalar_one()

    async def tamper() -> None:
        async with storage.open_local(key) as path:
            path.write_bytes(path.read_bytes() + b"tampered")

    h.run(tamper())
    assert _run(h, second["id"]) == "failed"
    assert (
        "approved artifact" in _get(h, second["id"])["failure_reason"]
        or "artifact" in (_get(h, second["id"])["failure_reason"])
    )


def test_deleted_input_blocks_new_runs(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    _db(h, lambda c: c.execute(delete(Dataset).where(Dataset.id == UUID(ds))))
    r = _execute(h, a["id"])
    assert r.status_code == 409
    assert "deleted" in r.json()["error"]["message"]


# ----------------------------------------------------------------------- roles, isolation


def test_viewers_cannot_approve_run_cancel_or_save(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    run = _execute(h, a["id"]).json()
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    assert _approve(h, pid, ds).status_code == 403
    assert _execute(h, a["id"]).status_code == 403
    assert h.client.post(f"{API}/executions/{run['id']}/cancel").status_code == 403
    assert (
        h.client.post(f"{API}/approvals/{a['id']}/revoke", json={"reason": "x" * 5}).status_code
        == 403
    )
    assert h.client.post(f"{API}/executions/{run['id']}/save-dataset", json={}).status_code == 403
    assert h.client.get(f"{API}/executions/{run['id']}").status_code == 200  # reads allowed


def test_cross_workspace_resources_are_invisible(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    run = _execute(h, a["id"]).json()
    _run(h, run["id"])
    h.as_user("intruder@example.com")
    for path in (
        f"/executions/{run['id']}",
        f"/executions/{run['id']}/output",
        f"/executions/{run['id']}/output/download",
        f"/executions/{run['id']}/rejected",
        f"/executions/{run['id']}/logs",
        f"/approvals/{a['id']}",
    ):
        assert h.client.get(f"{API}{path}").status_code == 404, path
    assert h.client.post(f"{API}/executions/{run['id']}/cancel").status_code == 404
    assert _execute(h, a["id"]).status_code == 404
    assert h.client.post(f"{API}/executions/{run['id']}/save-dataset", json={}).status_code == 404
    assert h.client.get(f"{API}/executions").json()["total"] == 0
    h.as_user(DEFAULT_EMAIL)


def test_unauthenticated_requests_are_refused(h: Harness) -> None:
    h.anonymous()
    assert h.client.get(f"{API}/executions").status_code == 401
    assert h.client.post(f"{API}/executions", json={"approval_id": str(uuid4())}).status_code in {
        401,
        403,
    }


def test_run_request_keeps_csrf_origin_and_approval_checks(h: Harness) -> None:
    """The CORS preflight fix (Idempotency-Key allowed) must not relax the POST itself."""
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    key = {"Idempotency-Key": "run-key-cors-0001"}
    body = {"approval_id": a["id"]}
    no_client = h.client.post(
        f"{API}/executions", json=body, headers={**key, "X-DataPilot-Client": "other"}
    )
    assert no_client.status_code == 403
    assert no_client.json()["error"]["code"] == "client_header_required"
    foreign = h.client.post(
        f"{API}/executions", json=body, headers={**key, "Origin": "https://evil.example.com"}
    )
    assert foreign.status_code == 403
    assert foreign.json()["error"]["code"] == "origin_not_allowed"
    unknown = h.client.post(f"{API}/executions", json={"approval_id": str(uuid4())}, headers=key)
    assert unknown.status_code == 404
    h.client.post(f"{API}/approvals/{a['id']}/revoke", json={"reason": "test"})
    revoked = h.client.post(f"{API}/executions", json=body, headers=key)
    assert revoked.status_code == 409
    assert revoked.json()["error"]["code"] == "approval_invalid"
    assert h.sent == []  # nothing was queued


# --------------------------------------------------------------------- lifecycle & failures


def test_cancel_queued_and_finished_runs(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    run = _execute(h, a["id"]).json()
    r = h.client.post(f"{API}/executions/{run['id']}/cancel")
    assert r.json()["status"] == "cancelled"
    assert _run(h, run["id"]) == "cancelled"  # a late delivery cannot resurrect it
    r = h.client.post(f"{API}/executions/{run['id']}/cancel")
    assert r.status_code == 409


class BlockingSandbox:
    """Waits until cancellation is observed through the heartbeat."""

    name = "fake"
    isolation = "process"
    image = None

    def __init__(self) -> None:
        self.started = threading.Event()

    def check(self) -> None:
        return None

    def run(
        self, files: Any, inputs: Any, *, limits: Any, label: str, kind: str, cancelled: Any = None
    ) -> SandboxRun:
        self.started.set()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if cancelled and cancelled():
                return SandboxRun(cancelled=True, exit_code=137)
            time.sleep(0.05)
        return SandboxRun(timed_out=True)


def test_cancel_during_execution_stops_the_sandbox_and_publishes_nothing(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    box = BlockingSandbox()
    result: dict[str, str] = {}
    thread = threading.Thread(target=lambda: result.update(s=_run(h, run["id"], box)))
    thread.start()
    assert box.started.wait(10)
    assert h.client.post(f"{API}/executions/{run['id']}/cancel").json()["status"] == "cancelling"
    thread.join(30)
    assert result["s"] == "cancelled"
    body = _get(h, run["id"])
    assert body["status"] == "cancelled"
    assert not body["has_output"]
    assert h.client.get(f"{API}/executions/{run['id']}/output").status_code == 404


class ScriptedSandbox:
    name = "fake"
    isolation = "process"
    image = None

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    def check(self) -> None:
        return None

    def run(self, files: Any, inputs: Any, **kw: Any) -> SandboxRun:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome  # type: ignore[no-any-return]


def _summary(**overrides: Any) -> dict[str, Any]:
    base = {
        "status": "succeeded",
        "failure_policy": "reject_and_continue",
        "rows_read": 4,
        "rows_written": 3,
        "rows_rejected": 0,
        "rows_filtered": 0,
        "rows_deduplicated": 1,
        "rejections": {},
        "warnings": [],
    }
    return {**base, **overrides}


OUT = b"transaction_id,customer_id,amount,status\nt1,c1,10.5,paid\nt2,UNKNOWN,20.0,refunded\n"


@pytest.mark.parametrize(
    ("outcome", "status", "code"),
    [
        (SandboxRun(timed_out=True, exit_code=137), "timed_out", "timeout"),
        (SandboxRun(oom_killed=True, exit_code=137), "failed", "out_of_memory"),
        (SandboxRun(exit_code=3, runner_error="unexpected_member: x"), "failed", "sandbox_error"),
        (
            SandboxRun(exit_code=0, results={"main": InputResult(exit_code=1, stderr_tail="boom")}),
            "failed",
            "pipeline_crashed",
        ),
        (
            SandboxRun(
                exit_code=0,
                results={
                    "main": InputResult(
                        exit_code=2, failure={"step": "quality", "reason": "3 of 4 rows rejected"}
                    )
                },
            ),
            "failed",
            "failure_policy_triggered",
        ),
        (  # the report claims 3 rows; the file holds 2: never published
            SandboxRun(
                exit_code=0,
                results={
                    "main": InputResult(exit_code=0, summary=_summary(), output=OUT, rejected=b"")
                },
            ),
            "failed",
            "output_contract_violation",
        ),
        (
            SandboxRun(
                exit_code=0,
                results={
                    "main": InputResult(exit_code=0, summary=_summary(), output_too_large=True)
                },
            ),
            "failed",
            "output_too_large",
        ),
    ],
)
def test_failures_are_recorded_accurately_without_publishing(
    h: Harness, outcome: SandboxRun, status: str, code: str
) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    assert _run(h, run["id"], ScriptedSandbox(outcome)) == status
    body = _get(h, run["id"])
    assert (body["status"], body["failure_code"]) == (status, code)
    assert not body["has_output"]
    assert not body["has_rejected"]


def test_transient_infrastructure_errors_retry_then_fail(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    down = ScriptedSandbox(SandboxUnavailable("Docker is not available."))
    for attempt in range(1, h.settings.execution_max_attempts):
        assert _run(h, run["id"], down) == "queued"
        body = _get(h, run["id"])
        # Exponential backoff: the re-queued run cannot be claimed before next_attempt_at.
        assert body["next_attempt_at"] is not None
        assert body["attempts"] == attempt
        assert _run(h, run["id"], down) == "queued"  # a duplicate delivery during backoff
        assert _get(h, run["id"])["attempts"] == attempt
        _elapse_backoff(h, run["id"])
    assert _run(h, run["id"], down) == "failed"
    body = _get(h, run["id"])
    assert body["failure_code"] == "infrastructure_unavailable"
    assert body["attempts"] == h.settings.execution_max_attempts
    assert [e["event"] for e in body_events(h, run["id"])].count("retry_scheduled") == (
        h.settings.execution_max_attempts - 1
    )


def _elapse_backoff(h: Harness, execution_id: str) -> None:
    from datetime import UTC, datetime, timedelta

    _db(
        h,
        lambda c: c.execute(
            update(PipelineExecution)
            .where(PipelineExecution.id == UUID(execution_id))
            .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        ),
    )


def body_events(h: Harness, execution_id: str) -> list[dict[str, Any]]:
    return h.client.get(f"{API}/executions/{execution_id}/logs").json()["items"]  # type: ignore[no-any-return]


def test_retry_delay_is_exponential_bounded_and_jittered(h: Harness) -> None:
    s = h.settings
    for attempt in (1, 2, 3, 10):
        base = min(
            s.execution_retry_base_seconds * 2 ** (attempt - 1), s.execution_retry_max_delay_seconds
        )
        for _ in range(20):
            d = worker.retry_delay(s, attempt)
            assert base <= d <= base * 1.25


def test_storage_failure_during_publication_retries_and_exposes_nothing(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    storage = h.runtime.storage.objects

    async def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(storage, "put_file", broken)
    assert _run(h, run["id"]) == "queued"
    assert not _get(h, run["id"])["has_output"]
    monkeypatch.undo()


def test_cancelled_while_publishing_discards_results(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    eid = UUID(run["id"])
    _db(h, lambda c: c.execute(update(PipelineExecution).values(status="cancelling")))
    state = h.run(worker._publish(ctx(h), eid, UUID(int=0), OUT, None, "succeeded", {}, []))
    assert state == "cancelled"
    storage = h.runtime.storage.objects
    assert not h.run(storage.exists(f"ws/{UUID(int=0)}/executions/{eid}/output.csv"))


def test_redis_outage_defers_dispatch_and_maintenance_recovers(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()

    def down(*_: Any, **__: Any) -> None:
        raise ConnectionError("redis down")

    monkeypatch.setattr(exec_queue, "enqueue", down)
    run = _execute(h, a["id"])
    assert run.status_code == 202
    body = run.json()
    assert body["status"] == "queued"
    assert body["enqueued_at"] is None
    events = [
        e["event"] for e in h.client.get(f"{API}/executions/{body['id']}/logs").json()["items"]
    ]
    assert "dispatch_deferred" in events
    sent: list[UUID] = []
    monkeypatch.setattr(exec_queue, "enqueue", lambda _s, i, connection=None: sent.append(i))
    counts = h.run(worker.maintain(ctx(h)))
    assert counts["dispatched"] == 1
    assert sent == [UUID(body["id"])]
    assert _get(h, body["id"])["enqueued_at"] is not None


def test_stale_runs_are_recovered_then_failed_after_max_attempts(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    eid = UUID(run["id"])

    def stale(attempts: int) -> Any:
        return lambda c: c.execute(
            update(PipelineExecution)
            .where(PipelineExecution.id == eid)
            .values(status="running", attempts=attempts, heartbeat_at=None)
        )

    _db(h, stale(1))
    assert h.run(worker.maintain(ctx(h)))["recovered"] == 1
    assert _get(h, run["id"])["status"] == "queued"
    _db(h, stale(h.settings.execution_max_attempts))
    h.run(worker.maintain(ctx(h)))
    body = _get(h, run["id"])
    assert body["status"] == "failed"
    assert body["failure_code"] == "infrastructure_unavailable"


def test_per_workspace_concurrency_limit(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    for _ in range(h.settings.execution_max_concurrent_per_workspace):
        assert _execute(h, a["id"]).status_code == 202
    r = _execute(h, a["id"])
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "quota_exceeded"


def test_rejected_records_are_separated_and_filterable(h: Harness) -> None:
    ds = _dataset(h)
    doc = plan_json(policy_requirements=[])
    import json as _json

    plan = _json.loads(doc)
    plan["steps"] = [s for s in plan["steps"] if s["op"] != "remove_duplicates"]
    h.llm.queue(_json.dumps(plan))
    pid = _plan(
        h,
        ds,
        use_policies=False,
        requirement="Fill missing customer ids with UNKNOWN and reject negative amounts.",
    ).json()["pipeline"]["id"]
    v = h.client.post(f"{API}/pipelines/{pid}/versions/1/validation").json()
    assert v["outcome"] == "ready_for_approval", [
        i for i in v["report"]["issues"] if i["severity"] in {"blocking", "review"}
    ]
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    assert _run(h, run["id"]) in {"succeeded", "succeeded_with_warnings"}
    body = _get(h, run["id"])
    assert body["metrics"]["rejected_rows"] == 1
    assert body["metrics"]["deduplicated_rows"] == 0
    rej = h.client.get(f"{API}/executions/{run['id']}/rejected").json()
    assert rej["total"] == 1
    item = rej["items"][0]
    assert item["input_row"] == 3
    assert item["column"] == "amount"
    assert item["record"]["transaction_id"] == "t2"
    reason = rej["reasons"][0]["reason"]
    filtered = h.client.get(
        f"{API}/executions/{run['id']}/rejected", params={"reason": reason}
    ).json()
    assert filtered["total"] == 1
    none = h.client.get(f"{API}/executions/{run['id']}/rejected", params={"reason": "x"}).json()
    assert none["total"] == 0
    dl = h.client.get(f"{API}/executions/{run['id']}/rejected/download")
    assert dl.status_code == 200
    assert b"t2" in dl.content


# ------------------------------------------------------------------------ schema-only binding


def test_schema_only_plan_binds_to_a_compatible_dataset_without_changing_its_hash(
    h: Harness,
) -> None:
    h.llm.queue(plan_json(policy_requirements=[]))
    r = h.client.post(
        f"{API}/pipelines/plan",
        json={
            "schema_source": SCHEMA,
            "requirement": "Remove duplicate transaction ids, fill missing customer ids with "
            "UNKNOWN and reject negative amounts.",
            "use_policies": False,
        },
    )
    assert r.status_code == 201, r.text
    pid = r.json()["pipeline"]["id"]
    spec_hash = r.json()["version"]["spec_hash"]
    v = h.client.post(f"{API}/pipelines/{pid}/versions/1/validation").json()
    assert v["outcome"] == "ready_for_approval", [
        i for i in v["report"]["issues"] if i["severity"] in {"blocking", "review"}
    ]
    good = _dataset(h)
    bad = h.client.post(
        f"{API}/datasets",
        files={"file": ("x.csv", b"transaction_id,amount,status,extra\nt1,1,paid,z\n", "text/csv")},
    ).json()["id"]
    preview = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/binding", json={"dataset_id": bad}
    ).json()
    assert not preview["compatible"]
    assert preview["missing"] == ["customer_id"]
    assert preview["additional"] == ["extra"]
    assert _approve(h, pid, bad).json()["error"]["code"] == "binding_incompatible"
    ok = h.client.post(f"{API}/pipelines/{pid}/versions/1/binding", json={"dataset_id": good})
    assert ok.json()["compatible"]
    assert ok.json()["source_kind"] == "schema_only"
    a = _approve(h, pid, good).json()
    run = _execute(h, a["id"]).json()
    assert _run(h, run["id"]) == "succeeded"
    assert _get(h, run["id"])["metrics"]["output_rows"] == 3
    version = h.client.get(f"{API}/pipelines/{pid}/versions/1").json()
    assert version["spec_hash"] == spec_hash  # binding never rewrites the plan


def test_registered_plan_cannot_bind_another_dataset(h: Harness) -> None:
    pid, _ = _ready(h)
    other = _dataset(h)
    p = h.client.post(f"{API}/pipelines/{pid}/versions/1/binding", json={"dataset_id": other})
    codes = {f["code"] for f in p.json()["findings"]}
    assert "dataset_plan_mismatch" in codes
    assert not p.json()["compatible"]


# --------------------------------------------------------------------------- resolutions


def test_only_allowlisted_review_findings_can_be_resolved(h: Harness) -> None:
    pid, _ = _ready(h)
    r = h.client.post(
        f"{API}/pipelines/{pid}/versions/1/review-resolutions",
        json={"fingerprint": "a" * 64, "note": "looks fine"},
    )
    assert r.status_code == 404
    assert h.client.get(f"{API}/pipelines/{pid}/versions/1/review-resolutions").json() == []
