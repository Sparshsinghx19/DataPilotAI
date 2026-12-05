"""M7 monitoring: history and metrics, alerts and rules, retry, lineage, quality, health.

Real runs through the M6 path (SQLite + process sandbox); failures are produced by real causes
(revoked approvals, unavailable infrastructure), not by writing statuses directly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update

from app.db.postgres import create_session_factory
from app.execution.sandbox import SandboxUnavailable
from app.models.dataset import Dataset
from app.models.execution import PipelineExecution
from app.models.identity import WorkspaceMember
from app.operations import heartbeat, monitor
from tests.auth_helpers import DEFAULT_EMAIL
from tests.execution.test_execution_api import (
    ScriptedSandbox,
    _approve,
    _db,
    _execute,
    _get,
    _ready,
    _run,
)
from tests.knowledge.conftest import Harness
from tests.knowledge.test_pipelines_api import _plan, plan_json

API = "/api/v1"
# Five unique transactions, one negative amount: the plan rejects exactly 1 of 5 rows (20%).
REJECTING_CSV = (
    b"transaction_id,customer_id,amount,status\n"
    b"t1,c1,10.5,paid\nt2,c2,20.0,refunded\nt3,c3,-5,paid\nt4,c4,30.25,paid\nt5,,7,paid\n"
)


def _sweep(h: Harness) -> dict[str, int]:
    return h.run(monitor.sweep(create_session_factory(h.engine), h.settings))  # type: ignore[no-any-return]


def _ready_with(h: Harness, data: bytes, name: str = "rejecting.csv") -> tuple[str, str]:
    r = h.client.post(f"{API}/datasets", files={"file": (name, data, "text/csv")})
    assert r.status_code == 201, r.text
    ds = str(r.json()["id"])
    h.llm.queue(plan_json(policy_requirements=[]))
    plan = _plan(h, ds, use_policies=False)
    pid = str(plan.json()["pipeline"]["id"])
    v = h.client.post(f"{API}/pipelines/{pid}/versions/1/validation")
    assert v.json()["outcome"] == "ready_for_approval", v.text
    return pid, ds


def _succeed(h: Harness, pid: str, ds: str) -> dict[str, Any]:
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    assert _run(h, run["id"]) == "succeeded"
    return _get(h, run["id"])  # type: ignore[no-any-return]


def _fail_with_revoked_approval(h: Harness, pid: str, ds: str) -> dict[str, Any]:
    a = _approve(h, pid, ds).json()
    run = _execute(h, a["id"]).json()
    h.client.post(f"{API}/approvals/{a['id']}/revoke", json={"reason": "revoked in test"})
    assert _run(h, run["id"]) == "failed"
    return _get(h, run["id"])  # type: ignore[no-any-return]


# ------------------------------------------------------------------------ history, overview


def test_history_and_overview_match_actual_runs(h: Harness) -> None:
    pid_a, ds_a = _ready(h)
    pid_b, ds_b = _ready_with(h, REJECTING_CSV)
    a = _succeed(h, pid_a, ds_a)
    b = _succeed(h, pid_b, ds_b)
    failed = _fail_with_revoked_approval(h, pid_a, ds_a)
    queued = _execute(h, _approve(h, pid_b, ds_b).json()["id"]).json()

    overview = h.client.get(f"{API}/operations/overview").json()
    assert overview["total"] == 4
    assert overview["succeeded"] == 2
    assert overview["failed"] == 1
    assert overview["queued"] == 1
    # queued runs are not failures and not in the success-rate denominator
    assert overview["success_rate_denominator"] == 3
    assert overview["success_rate"] == 2 / 3
    assert overview["input_rows"] == a["metrics"]["input_rows"] + b["metrics"]["input_rows"]
    assert overview["rejected_rows"] == 1
    assert overview["rejection_rate"] == 1 / 9  # 1 rejected of 4 + 5 input rows
    assert overview["duration_samples"] == 3
    assert overview["duration_median_ms"] is not None
    assert overview["duration_p95_ms"] is None  # fewer than 20 samples: not shown
    assert b["metrics"]["rejected_rows"] == 1
    assert b["metrics"]["timings"]["publish_ms"] >= 0
    assert set(b["metrics"]["output_null_counts"]) == {
        "transaction_id",
        "customer_id",
        "amount",
        "status",
    }
    assert (
        b["metrics"]["output_null_counts"]["customer_id"] == 0
    )  # the plan fills missing customers

    hist = h.client.get(f"{API}/operations/executions").json()
    assert hist["total"] == 4
    assert hist["items"][0]["id"] == queued["id"]  # newest first
    by_id = {i["id"]: i for i in hist["items"]}
    assert by_id[queued["id"]]["input_rows"] is None  # not measured yet, never zero
    assert by_id[queued["id"]]["duration_ms"] is None
    assert by_id[b["id"]]["rejected_rows"] == 1
    assert by_id[b["id"]]["dataset_name"] == "rejecting"
    assert by_id[b["id"]]["trigger"] == "manual"
    assert by_id[failed["id"]]["failure_code"] == "approval_invalid"

    def count(**params: Any) -> int:
        r = h.client.get(f"{API}/operations/executions", params=params)
        assert r.status_code == 200, r.text
        return int(r.json()["total"])

    assert count(status=["failed"]) == 1
    assert count(status=["succeeded", "queued"]) == 3
    assert count(pipeline_id=pid_b) == 2
    assert count(dataset_id=ds_a) == 2
    assert count(trigger="scheduled") == 0
    assert count(q=a["id"]) == 1
    page = h.client.get(f"{API}/operations/executions", params={"limit": 2, "offset": 2}).json()
    assert len(page["items"]) == 2
    longest = h.client.get(
        f"{API}/operations/executions", params={"sort": "duration_ms", "order": "desc"}
    ).json()["items"]
    durations = [i["duration_ms"] for i in longest if i["duration_ms"] is not None]
    assert durations == sorted(durations, reverse=True)
    assert longest[-1]["duration_ms"] is None  # unmeasured last
    activity = h.client.get(f"{API}/operations/activity").json()
    assert sum(p["succeeded"] + p["failed"] + p["active"] for p in activity["points"]) == 4
    health = h.client.get(f"{API}/operations/pipeline-health").json()
    assert {p["pipeline_id"] for p in health} == {pid_a, pid_b}
    perf = h.client.get(f"{API}/operations/performance").json()
    assert perf["measured_usage"]["available"] is False
    assert perf["configured_limits"]["memory_mb"] == h.settings.execution_memory_mb
    assert perf["stages"]["publish_ms"]["samples"] == 2


def test_bad_history_filters_are_rejected(h: Harness) -> None:
    for params in (
        {"status": ["exploded"]},
        {"sort": "id; drop"},
        {"limit": 1000},
        {"q": "x" * 200},
    ):
        assert h.client.get(f"{API}/operations/executions", params=params).status_code == 422


# ---------------------------------------------------------------------------------- alerts


def test_failure_alerts_dedupe_and_auto_resolve_on_recovery(h: Harness) -> None:
    pid, ds = _ready(h)
    first = _fail_with_revoked_approval(h, pid, ds)
    assert _sweep(h)["evaluated"] == 1
    assert _sweep(h)["evaluated"] == 0  # each finished run is evaluated once
    _fail_with_revoked_approval(h, pid, ds)
    _sweep(h)
    alerts = h.client.get(f"{API}/alerts").json()["items"]
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["category"] == "execution_failed"
    assert alert["occurrence_count"] == 2
    assert alert["pipeline_id"] == pid
    assert alert["execution_id"] != first["id"]  # points at the latest occurrence
    assert "approve again" in alert["remediation"]
    counts = h.client.get(f"{API}/alerts/counts").json()
    assert counts["open"] == 1

    ack = h.client.post(f"{API}/alerts/{alert['id']}/acknowledge")
    assert ack.json()["status"] == "acknowledged"
    assert ack.json()["acknowledged_by_user_id"] is not None
    _succeed(h, pid, ds)
    _sweep(h)
    resolved = h.client.get(f"{API}/alerts/{alert['id']}").json()
    assert resolved["status"] == "resolved"
    assert "later run of this pipeline version succeeded" in resolved["resolution_reason"]
    # a new failure after resolution is a new incident
    _fail_with_revoked_approval(h, pid, ds)
    _sweep(h)
    assert h.client.get(f"{API}/alerts", params={"status": "open"}).json()["total"] == 1
    assert h.client.get(f"{API}/alerts").json()["total"] == 2


def test_manual_resolution_and_permissions(h: Harness) -> None:
    pid, ds = _ready(h)
    _fail_with_revoked_approval(h, pid, ds)
    _sweep(h)
    alert = h.client.get(f"{API}/alerts").json()["items"][0]
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    assert h.client.get(f"{API}/alerts/{alert['id']}").status_code == 200
    assert h.client.post(f"{API}/alerts/{alert['id']}/acknowledge").status_code == 403
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="owner")))
    assert (
        h.client.post(f"{API}/alerts/{alert['id']}/resolve", json={"reason": "x"}).status_code
        == 422
    )
    r = h.client.post(f"{API}/alerts/{alert['id']}/resolve", json={"reason": "Approval rotated."})
    assert r.json()["status"] == "resolved"
    assert h.client.post(f"{API}/alerts/{alert['id']}/acknowledge").status_code == 409
    h.as_user("intruder@example.com")
    assert h.client.get(f"{API}/alerts/{alert['id']}").status_code == 404
    assert h.client.post(f"{API}/alerts/{alert['id']}/acknowledge").status_code == 404
    assert h.client.get(f"{API}/alerts").json()["total"] == 0
    assert h.client.get(f"{API}/alerts/counts").json()["open"] == 0
    h.as_user(DEFAULT_EMAIL)


def test_monitoring_rule_alerts_without_changing_the_run(h: Harness) -> None:
    pid, ds = _ready_with(h, REJECTING_CSV)
    r = h.client.post(
        f"{API}/monitoring-rules",
        json={"kind": "rejection_rate", "threshold_percent": 10, "severity": "warning"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["threshold_percent"] == 10
    h.client.post(f"{API}/monitoring-rules", json={"kind": "empty_output"})
    h.client.post(
        f"{API}/monitoring-rules",
        json={"kind": "null_percentage", "threshold_percent": 50, "column": "customer_id"},
    )
    run = _succeed(h, pid, ds)
    assert run["status"] == "succeeded"  # reject-and-continue: the policy kept it successful
    assert run["metrics"]["rejected_rows"] == 1
    assert run["metrics"]["output_rows"] == 4
    _sweep(h)
    assert _get(h, run["id"])["status"] == "succeeded"  # the rule never changes the run
    alerts = h.client.get(f"{API}/alerts").json()["items"]
    assert [a["category"] for a in alerts] == ["quality_threshold"]
    assert alerts[0]["details"]["measured_bps"] == 2000.0
    assert "20.00%" in alerts[0]["message"]
    assert "not the pipeline's failure policy" in alerts[0]["remediation"]
    # raising the threshold above the measured rate: the next run resolves the alert
    rule_id = r.json()["id"]
    h.client.patch(f"{API}/monitoring-rules/{rule_id}", json={"threshold_percent": 25})
    _succeed(h, pid, ds)
    _sweep(h)
    assert h.client.get(f"{API}/alerts/{alerts[0]['id']}").json()["status"] == "resolved"
    assert h.client.delete(f"{API}/monitoring-rules/{rule_id}").status_code == 204
    assert len(h.client.get(f"{API}/monitoring-rules").json()) == 2


def test_rule_validation_and_volume_baseline_requires_history(h: Harness) -> None:
    for body in (
        {"kind": "rejection_rate"},
        {"kind": "rejection_rate", "threshold_percent": 150},
        {"kind": "volume_change", "threshold_percent": -1},
        {"kind": "bogus"},
    ):
        assert h.client.post(f"{API}/monitoring-rules", json=body).status_code == 422, body
    pid, ds = _ready(h)
    h.client.post(
        f"{API}/monitoring-rules",
        json={"kind": "volume_change", "threshold_percent": 10, "min_baseline_runs": 3},
    )
    for _ in range(2):
        _succeed(h, pid, ds)
    _sweep(h)
    # two runs: insufficient comparable history, no verdict (and no fabricated alert)
    assert h.client.get(f"{API}/alerts").json()["total"] == 0


def test_worker_unavailable_alert_and_recovery(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    old = datetime.now(UTC) - timedelta(minutes=10)
    _db(
        h,
        lambda c: c.execute(
            update(PipelineExecution)
            .where(PipelineExecution.id == UUID(run["id"]))
            .values(created_at=old)
        ),
    )
    _sweep(h)
    alerts = h.client.get(f"{API}/alerts").json()["items"]
    assert [a["category"] for a in alerts] == ["worker_unavailable"]
    status = h.client.get(f"{API}/operations/health").json()
    assert status["worker"]["status"] == "unavailable"
    assert status["scheduler"]["status"] == "unavailable"

    async def beat() -> None:
        async with create_session_factory(h.engine)() as session:
            await heartbeat.beat(session, "worker-test", "worker", {"sandbox_ready": True})

    h.run(beat())
    _sweep(h)
    assert h.client.get(f"{API}/alerts").json()["items"][0]["status"] == "resolved"
    status = h.client.get(f"{API}/operations/health").json()
    assert status["worker"]["status"] == "ok"
    assert status["runner"]["status"] == "ok"
    text = str(status).lower()
    for leak in ("host", "redis://", "postgres", "password", "worker-test", "\\\\", "/var/"):
        assert leak not in text


# ----------------------------------------------------------------------------------- retry


def test_transient_failure_is_retryable_and_deterministic_is_not(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _execute(h, _approve(h, pid, ds).json()["id"]).json()
    down = ScriptedSandbox(SandboxUnavailable("Docker is not available."))
    for _ in range(h.settings.execution_max_attempts):
        _db(h, lambda c: c.execute(update(PipelineExecution).values(next_attempt_at=None)))
        _run(h, run["id"], down)
    assert _get(h, run["id"])["failure_code"] == "infrastructure_unavailable"
    verdict = h.client.get(f"{API}/operations/executions/{run['id']}/retry").json()
    assert verdict["eligible"] is True
    assert verdict["category"] == "transient"
    assert verdict["infrastructure_attempts"] == h.settings.execution_max_attempts
    retried = h.client.post(f"{API}/operations/executions/{run['id']}/retry")
    assert retried.status_code == 202, retried.text
    new = retried.json()
    assert new["trigger"] == "retry"
    assert new["retry_of_execution_id"] == run["id"]
    assert new["id"] != run["id"]
    # double submission while the retry is active is refused (no duplicate runs)
    again = h.client.post(f"{API}/operations/executions/{run['id']}/retry")
    assert again.status_code == 409
    assert _run(h, new["id"]) == "succeeded"
    chain = h.client.get(f"{API}/operations/executions/{new['id']}/retry").json()["attempts"]
    assert [c["id"] for c in chain] == [run["id"], new["id"]]
    original = _get(h, run["id"])
    assert original["status"] == "failed"  # the original failure history is kept

    failed = _fail_with_revoked_approval(h, pid, ds)
    verdict = h.client.get(f"{API}/operations/executions/{failed['id']}/retry").json()
    assert verdict["eligible"] is False
    assert verdict["category"] == "deterministic"
    assert any("approve again" in r for r in verdict["reasons"])
    assert h.client.post(f"{API}/operations/executions/{failed['id']}/retry").status_code == 409


def test_retry_rechecks_approval_and_role(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    run = _execute(h, a["id"]).json()
    h.client.post(f"{API}/executions/{run['id']}/cancel")
    assert h.client.get(f"{API}/operations/executions/{run['id']}/retry").json()["eligible"]
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    assert h.client.post(f"{API}/operations/executions/{run['id']}/retry").status_code == 403
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="owner")))
    h.client.post(f"{API}/approvals/{a['id']}/revoke", json={"reason": "rotated keys"})
    verdict = h.client.get(f"{API}/operations/executions/{run['id']}/retry").json()
    assert verdict["eligible"] is False
    assert "revoked" in " ".join(verdict["approval_reasons"])


# --------------------------------------------------------------------------------- lineage


def test_lineage_connects_two_generations_through_provenance(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _succeed(h, pid, ds)
    saved = h.client.post(f"{API}/executions/{run['id']}/save-dataset", json={"name": "clean tx"})
    derived = saved.json()["dataset_id"]
    failed = _fail_with_revoked_approval(h, pid, ds)

    g = h.client.get(
        f"{API}/operations/lineage", params={"kind": "dataset", "id": ds, "direction": "downstream"}
    ).json()
    ids = {n["id"] for n in g["nodes"]}
    assert f"execution:{run['id']}" in ids
    assert f"dataset:{derived}" in ids
    assert f"execution:{failed['id']}" in ids
    edges = {(e["source"], e["target"], e["kind"]) for e in g["edges"]}
    assert (f"dataset:{ds}", f"execution:{run['id']}", "input") in edges
    assert (f"execution:{run['id']}", f"dataset:{derived}", "produced") in edges
    # a failed run has no output; a planned dependency is marked planned
    assert not any(e[0] == f"execution:{failed['id']}" for e in edges)
    planned = [e for e in g["edges"] if e["kind"] == "planned_from"]
    assert planned
    assert all(e["planned"] for e in planned)
    failed_node = next(n for n in g["nodes"] if n["id"] == f"execution:{failed['id']}")
    assert failed_node["status"] == "failed"
    assert failed_node["materialized"] is False

    up = h.client.get(
        f"{API}/operations/lineage",
        params={"kind": "dataset", "id": derived, "direction": "upstream"},
    ).json()
    up_ids = {n["id"] for n in up["nodes"]}
    assert {f"execution:{run['id']}", f"dataset:{ds}"} <= up_ids
    assert any(n["type"] == "version" for n in up["nodes"])
    derived_node = next(n for n in up["nodes"] if n["id"] == f"dataset:{derived}")
    assert derived_node["meta"]["derived"] is True

    bounded = h.client.get(
        f"{API}/operations/lineage", params={"kind": "dataset", "id": ds, "depth": 1}
    ).json()
    assert all(n["type"] != "dataset" or n["id"] == f"dataset:{ds}" for n in bounded["nodes"])
    assert bounded["truncated"]


def test_lineage_keeps_provenance_of_a_deleted_input_and_is_isolated(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _succeed(h, pid, ds)
    _db(h, lambda c: c.execute(delete(Dataset).where(Dataset.id == UUID(ds))))
    g = h.client.get(
        f"{API}/operations/lineage",
        params={"kind": "execution", "id": run["id"], "direction": "upstream"},
    ).json()
    deleted = [n for n in g["nodes"] if n["status"] == "deleted"]
    assert len(deleted) == 1
    assert deleted[0]["label"] == "tx"
    assert deleted[0]["meta"]["checksum"]
    assert any(
        n["type"] == "output"
        for n in h.client.get(
            f"{API}/operations/lineage",
            params={"kind": "execution", "id": run["id"], "direction": "downstream"},
        ).json()["nodes"]
    )
    h.as_user("intruder@example.com")
    for params in (
        {"kind": "execution", "id": run["id"]},
        {"kind": "pipeline", "id": pid},
    ):
        assert h.client.get(f"{API}/operations/lineage", params=params).status_code == 404
    assert (
        h.client.get(
            f"{API}/operations/lineage/columns", params={"pipeline_id": pid, "version": 1}
        ).status_code
        == 404
    )
    h.as_user(DEFAULT_EMAIL)


def test_column_lineage_is_deterministic_and_observed_output_verified(h: Harness) -> None:
    pid, ds = _ready(h)
    run = _succeed(h, pid, ds)
    r = h.client.get(
        f"{API}/operations/lineage/columns",
        params={"pipeline_id": pid, "version": 1, "execution_id": run["id"]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    planned = body["planned"]
    assert planned["complete"] is True
    outputs = {o["column"]: o for o in planned["outputs"]}
    assert set(outputs) == {"transaction_id", "customer_id", "amount", "status"}
    assert outputs["customer_id"]["source"] == "customer_id"
    assert "missing values filled" in outputs["customer_id"]["transformations"][0]["effect"]
    effects = {e["op"] for e in planned["row_effects"]}
    assert effects == {"remove_duplicates", "validate_range"}
    assert body["observed"]["output_header_verified"] is True
    assert body["observed"]["output_columns"] == list(outputs)


# --------------------------------------------------------------------------------- quality


def test_quality_trend_schema_compare_and_candidates(h: Harness) -> None:
    pid, ds = _ready_with(h, REJECTING_CSV)
    _succeed(h, pid, ds)
    _succeed(h, pid, ds)
    q = h.client.get(f"{API}/operations/quality", params={"pipeline_id": pid}).json()
    assert len(q["points"]) == 2
    assert q["points"][0]["rejection_rate"] == 0.2
    assert q["points"][0]["filtered_rows"] == 0
    assert q["series_count"] == 1
    assert q["mixed_series"] is False
    assert q["top_rejection_reasons"][0]["step_id"] == "amount_range"
    assert q["top_rejection_reasons"][0]["count"] == 2

    other = h.client.post(
        f"{API}/datasets",
        files={
            "file": (
                "drifted.csv",
                b"transaction_id,amount,status,channel\nt1,abc,paid,web\n",
                "text/csv",
            )
        },
    ).json()["id"]
    cmp = h.client.get(
        f"{API}/operations/schema-compare",
        params={"dataset_id": other, "against_dataset_id": ds, "pipeline_id": pid, "version": 1},
    )
    assert cmp.status_code == 200, cmp.text
    body = cmp.json()
    assert body["against_dataset"]["missing"] == ["customer_id"]
    assert body["against_dataset"]["added"] == ["channel"]
    assert body["against_dataset"]["renames_inferred"] is False
    assert {"column": "amount", "kind": "type", "from": "float", "to": "string"} in body[
        "against_dataset"
    ]["changes"]
    plan = body["against_plan"]
    assert plan["compatible"] is False
    assert {"missing_columns", "additional_columns"} <= set(plan["breaking"])
    # the drifted dataset cannot be approved for this plan (the binding blocks it)
    approval = _approve(h, pid, other)
    assert approval.status_code == 409
    assert approval.json()["error"]["code"] == "binding_incompatible"
    assert (
        h.client.get(f"{API}/operations/schema-compare", params={"dataset_id": ds}).status_code
        == 422
    )


def test_candidates_detect_newer_data_but_never_bind_it(h: Harness) -> None:
    pid, ds = _ready(h)
    a = _approve(h, pid, ds).json()
    s = h.client.post(
        f"{API}/schedules",
        json={"approval_id": a["id"], "kind": "interval", "interval_seconds": 3600},
    ).json()
    h.client.post(
        f"{API}/datasets",
        files={
            "file": (
                "tx-december.csv",
                b"transaction_id,customer_id,amount,status\nt9,c9,1,paid\n",
                "text/csv",
            )
        },
    )
    c = h.client.get(f"{API}/operations/schedules/{s['id']}/candidates").json()
    assert [x["name"] for x in c["candidates"]] == ["tx-december"]
    # this plan was built from a registered dataset: other inputs need a schema-only plan and
    # their own approval; nothing is bound automatically
    assert c["candidates"][0]["compatible"] is False
    assert h.client.get(f"{API}/schedules/{s['id']}").json()["dataset_id"] == ds
    rows = _db(h, lambda c_: c_.execute(select(PipelineExecution))).all()
    assert rows == []


def test_schema_change_history_distinguishes_no_history_from_no_change(h: Harness) -> None:
    pid, ds = _ready_with(h, REJECTING_CSV)
    url = f"{API}/operations/schema-changes"
    empty = h.client.get(url, params={"pipeline_id": pid}).json()
    assert empty == {"comparisons": 0, "runs_observed": 0, "changes": []}
    _succeed(h, pid, ds)
    one = h.client.get(url, params={"pipeline_id": pid}).json()
    assert one["comparisons"] == 0  # a single run has nothing to be compared with
    assert one["runs_observed"] == 1
    _succeed(h, pid, ds)
    two = h.client.get(url, params={"pipeline_id": pid}).json()
    assert two["comparisons"] == 1
    assert two["changes"] == []  # same approved input: compared, and nothing changed
