"""M7 scheduling: durable occurrences, approval lifecycle, concurrency, misfire, recovery.

SQLite + the process sandbox (as the M6 tests). Row locks are no-ops on SQLite, so duplicate
prevention here is proven by the unique constraints alone; the live PostgreSQL scenario covers
SKIP LOCKED.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from app.db.postgres import create_session_factory
from app.models.dataset import Dataset
from app.models.execution import PipelineApproval, PipelineExecution
from app.models.identity import WorkspaceMember
from app.models.operations import (
    OperationalAlert,
    PipelineSchedule,
    PipelineScheduleOccurrence,
    PipelineScheduleRevision,
)
from app.operations import scheduler, schedules
from tests.auth_helpers import DEFAULT_EMAIL
from tests.execution.test_execution_api import _approve, _db, _get, _ready, _run
from tests.knowledge.conftest import Harness

API = "/api/v1"


def sctx(h: Harness, instance: str = "sched-a") -> scheduler.Context:
    return scheduler.Context(
        settings=h.settings,
        sessions=create_session_factory(h.engine),
        storage=h.runtime.storage.objects,
        instance=instance,
    )


def _schedule(h: Harness, approval_id: str, **timing: Any) -> Any:
    body = {
        "approval_id": approval_id,
        "name": "nightly",
        "kind": "interval",
        "interval_seconds": 600,
    }
    body.update(timing)
    return h.client.post(f"{API}/schedules", json=body)


def _setup(h: Harness, **timing: Any) -> tuple[str, str, dict[str, Any]]:
    pid, ds = _ready(h)
    approval = _approve(h, pid, ds).json()
    r = _schedule(h, approval["id"], **timing)
    assert r.status_code == 201, r.text
    return pid, approval["id"], r.json()


def _next(h: Harness, schedule_id: str) -> datetime:
    value = _db(
        h,
        lambda c: c.execute(
            select(PipelineSchedule.next_run_at).where(PipelineSchedule.id == UUID(schedule_id))
        ),
    ).scalar_one()
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _tick(h: Harness, now: datetime, instance: str = "sched-a") -> dict[str, int]:
    return h.run(scheduler.tick(sctx(h, instance), now=now))  # type: ignore[no-any-return]


def _occurrences(h: Harness, schedule_id: str) -> list[dict[str, Any]]:
    return h.client.get(f"{API}/schedules/{schedule_id}/occurrences").json()["items"]  # type: ignore[no-any-return]


def _executions(h: Harness) -> list[Any]:
    return list(_db(h, lambda c: c.execute(select(PipelineExecution))).all())


def _due(h: Harness, schedule_id: str) -> datetime:
    return _next(h, schedule_id) + timedelta(seconds=1)


# ------------------------------------------------------------------------------ happy path


def test_scheduled_occurrence_submits_through_m6_and_runs(h: Harness) -> None:
    _pid, approval_id, s = _setup(h)
    assert s["state"] == "active"
    assert s["version"] == 1
    assert s["approval_id"] == approval_id
    assert len(s["upcoming"]) == 5
    assert s["upcoming"][0]["beyond_approval"] is False
    revisions = _db(
        h, lambda c: c.execute(select(func.count()).select_from(PipelineScheduleRevision))
    ).scalar_one()
    assert revisions == 1
    first_due = _next(h, s["id"])

    counts = _tick(h, _due(h, s["id"]))
    assert counts["occurrences"] == 1
    assert counts["submitted"] == 1
    occ = _occurrences(h, s["id"])
    assert [o["status"] for o in occ] == ["submitted"]
    assert occ[0]["trigger"] == "scheduled"
    run = _get(h, str(occ[0]["execution_id"]))
    assert run["trigger"] == "scheduled"
    assert run["schedule_id"] == s["id"]
    assert run["occurrence_id"] == occ[0]["id"]
    assert run["status"] == "queued"
    assert UUID(run["id"]) in h.sent  # type: ignore[attr-defined]
    # the worker re-verifies the approval deeply and runs it
    assert _run(h, run["id"]) == "succeeded"
    assert _next(h, s["id"]) == first_due + timedelta(seconds=600)
    history = h.client.get(f"{API}/operations/executions", params={"trigger": "scheduled"}).json()
    assert history["total"] == 1
    assert history["items"][0]["schedule_name"] == "nightly"
    assert history["items"][0]["scheduled_for"] is not None


def test_preview_flags_occurrences_beyond_approval(h: Harness) -> None:
    pid, ds = _ready(h)
    approval = _approve(h, pid, ds).json()
    r = h.client.post(
        f"{API}/schedules/preview",
        json={
            "kind": "daily",
            "time_of_day": "06:00",
            "timezone": "Asia/Kolkata",
            "approval_id": approval["id"],
            "count": 10,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cron_expression"] == "0 6 * * *"
    flags = [o["beyond_approval"] for o in body["occurrences"]]
    assert flags[0] is False  # 7-day approval, 10 daily occurrences
    assert flags[-1] is True
    assert body["covered_by_approval"] == flags.count(False)
    bad = h.client.post(
        f"{API}/schedules/preview", json={"kind": "cron", "cron_expression": "* * * * *"}
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_schedule"


def test_schedule_requires_valid_approval_and_writer(h: Harness) -> None:
    pid, ds = _ready(h)
    approval = _approve(h, pid, ds).json()
    h.client.post(f"{API}/approvals/{approval['id']}/revoke", json={"reason": "no longer needed"})
    r = _schedule(h, approval["id"])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "approval_invalid"
    fresh = _approve(h, pid, ds).json()
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    assert _schedule(h, fresh["id"]).status_code == 403
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="owner")))


# ---------------------------------------------------------------------- approval lifecycle


@pytest.mark.parametrize(
    ("invalidate", "code"),
    [
        ("revoke", "approval_revoked"),
        ("expire", "approval_expired"),
        ("validator", "validation_stale"),
        ("dataset", "input_changed"),
        ("membership", "principal_unauthorized"),
        ("policy", "policy_changed"),
    ],
)
def test_invalidated_authorization_blocks_without_dispatch(
    h: Harness, invalidate: str, code: str
) -> None:
    _pid, approval_id, s = _setup(h)
    aid = UUID(approval_id)
    if invalidate == "revoke":
        h.client.post(f"{API}/approvals/{approval_id}/revoke", json={"reason": "compromised"})
    elif invalidate == "expire":
        _db(
            h,
            lambda c: c.execute(
                update(PipelineApproval)
                .where(PipelineApproval.id == aid)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            ),
        )
    elif invalidate == "validator":
        _db(
            h,
            lambda c: c.execute(
                update(PipelineApproval)
                .where(PipelineApproval.id == aid)
                .values(validator_version="0.0.1")
            ),
        )
    elif invalidate == "dataset":
        _db(h, lambda c: c.execute(update(Dataset).values(checksum_sha256="0" * 64)))
    elif invalidate == "membership":
        _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    elif invalidate == "policy":
        _db(
            h,
            lambda c: c.execute(
                update(PipelineApproval)
                .where(PipelineApproval.id == aid)
                .values(policy_context_hash="f" * 64)
            ),
        )
    before = len(_executions(h))
    counts = _tick(h, _due(h, s["id"]))
    assert counts["blocked"] == 1
    assert len(_executions(h)) == before  # nothing dispatched
    if invalidate == "membership":
        _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="owner")))
    detail = h.client.get(f"{API}/schedules/{s['id']}").json()
    assert detail["state"] == "blocked"
    assert detail["state_code"] == code, detail["state_reason"]
    assert detail["next_run_at"] is None
    occ = _occurrences(h, s["id"])
    assert occ[0]["status"] == "blocked"
    assert occ[0]["reason_code"] == code
    alert = h.client.get(f"{API}/alerts", params={"schedule_id": s["id"]}).json()["items"]
    assert len(alert) == 1
    assert alert[0]["severity"] == "critical"
    assert alert[0]["status"] == "open"
    # nothing more is generated while blocked
    _tick(h, datetime.now(UTC) + timedelta(days=1))
    assert len(_occurrences(h, s["id"])) == 1


def test_reapproval_attach_and_explicit_resume(h: Harness) -> None:
    pid, approval_id, s = _setup(h)
    h.client.post(f"{API}/approvals/{approval_id}/revoke", json={"reason": "rotate"})
    _tick(h, _due(h, s["id"]))
    assert h.client.get(f"{API}/schedules/{s['id']}").json()["state"] == "blocked"
    # resuming with the revoked approval is refused
    r = h.client.post(f"{API}/schedules/{s['id']}/state", json={"action": "resume"})
    assert r.status_code == 409
    assert "revoked" in r.json()["error"]["message"]
    ds = h.client.get(f"{API}/schedules/{s['id']}").json()["dataset_id"]
    fresh = _approve(h, pid, ds).json()
    attached = h.client.post(
        f"{API}/schedules/{s['id']}/approval", json={"approval_id": fresh["id"]}
    )
    assert attached.status_code == 200, attached.text
    assert attached.json()["state"] == "blocked"  # attaching alone does not resume
    resumed = h.client.post(f"{API}/schedules/{s['id']}/state", json={"action": "resume"})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["state"] == "active"
    assert resumed.json()["approval_id"] == fresh["id"]
    alerts = h.client.get(f"{API}/alerts", params={"schedule_id": s["id"]}).json()["items"]
    assert alerts[0]["status"] == "resolved"
    counts = _tick(h, _due(h, s["id"]))
    assert counts["submitted"] == 1, (counts, _occurrences(h, s["id"]))
    # the historical blocked occurrence is kept unchanged
    statuses = [o["status"] for o in _occurrences(h, s["id"])]
    assert sorted(statuses) == ["blocked", "submitted"]
    revisions = (
        _db(
            h,
            lambda c: c.execute(
                select(PipelineScheduleRevision.change).order_by(PipelineScheduleRevision.revision)
            ),
        )
        .scalars()
        .all()
    )
    assert list(revisions) == ["created", "approval_attached", "resume"]


def test_attaching_an_approval_of_another_pipeline_is_refused(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    other_pid, other_ds = _ready(h)
    other = _approve(h, other_pid, other_ds).json()
    r = h.client.post(f"{API}/schedules/{s['id']}/approval", json={"approval_id": other["id"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "approval_mismatch"


# ------------------------------------------------------------------ concurrency, recovery


def test_concurrent_schedulers_record_one_occurrence_and_one_run(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    due = _due(h, s["id"])
    first = _tick(h, due, "sched-a")
    second = _tick(h, due, "sched-b")
    assert first["occurrences"] == 1
    assert second["occurrences"] == 0
    # a scheduler with a stale view materializes the same due time: the unique constraint wins
    _db(
        h,
        lambda c: c.execute(
            update(PipelineSchedule).values(next_run_at=due - timedelta(seconds=1))
        ),
    )
    stale = h.run(scheduler.materialize(sctx(h, "sched-c"), UUID(s["id"]), due))
    assert stale == []
    assert len(_occurrences(h, s["id"])) == 1
    assert len(_executions(h)) == 1


def test_submission_is_idempotent_after_a_crash(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    due = _due(h, s["id"])
    pending = h.run(scheduler.materialize(sctx(h), UUID(s["id"]), due))
    assert len(pending) == 1
    occ_id = pending[0]

    async def submit() -> str:
        async with create_session_factory(h.engine)() as session:
            return await schedules.submit(session, h.runtime.storage.objects, h.settings, occ_id)

    assert h.run(submit()) == "submitted"
    # crash after the run was recorded but before the occurrence was marked: re-processing
    # links the existing run instead of creating another
    _db(
        h,
        lambda c: c.execute(
            update(PipelineScheduleOccurrence).values(status="pending", claimed_at=None)
        ),
    )
    assert h.run(submit()) == "submitted"
    assert len(_executions(h)) == 1


def test_claimed_occurrence_is_recovered_after_the_lease(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    due = _due(h, s["id"])
    pending = h.run(scheduler.materialize(sctx(h), UUID(s["id"]), due))
    # another scheduler claimed it and died
    _db(
        h,
        lambda c: c.execute(
            update(PipelineScheduleOccurrence).values(
                claimed_at=datetime.now(UTC), claimed_by="dead"
            )
        ),
    )
    assert _tick(h, datetime.now(UTC))["submitted"] == 0  # lease still held
    lease = timedelta(seconds=h.settings.schedule_claim_lease_seconds + 5)
    _db(
        h,
        lambda c: c.execute(
            update(PipelineScheduleOccurrence).values(claimed_at=datetime.now(UTC) - lease)
        ),
    )
    assert _tick(h, datetime.now(UTC))["submitted"] == 1
    assert _occurrences(h, s["id"])[0]["id"] == str(pending[0])


def test_overlap_skips_while_previous_run_is_active(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    _tick(h, _due(h, s["id"]))  # first run queued, not executed
    counts = _tick(h, _due(h, s["id"]))
    assert counts["skipped"] == 1
    occ = _occurrences(h, s["id"])
    assert occ[0]["status"] == "skipped"
    assert occ[0]["reason_code"] == "overlap"
    assert len(_executions(h)) == 1


def test_downtime_records_bounded_missed_occurrences_and_no_burst(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    # ~288 occurrences missed; 400 s after the latest one (beyond the 300 s grace)
    late = _next(h, s["id"]) + timedelta(days=2, seconds=400)
    counts = _tick(h, late)
    assert counts["occurrences"] == 0  # skip policy: nothing runs late
    occ = _occurrences(h, s["id"])
    assert len(occ) == h.settings.schedule_max_missed_recorded
    assert {o["status"] for o in occ} == {"missed"}
    assert any("earlier occurrence(s) were also missed" in (o["reason"] or "") for o in occ)
    assert len(_executions(h)) == 0
    assert _next(h, s["id"]) > late


def test_run_latest_misfire_policy_runs_one_late_occurrence(h: Harness) -> None:
    _pid, _aid, s = _setup(h, misfire_policy="run_latest")
    late = _next(h, s["id"]) + timedelta(hours=3, seconds=400)
    counts = _tick(h, late)
    assert counts["submitted"] == 1
    statuses = [o["status"] for o in _occurrences(h, s["id"])]
    assert statuses.count("submitted") == 1
    assert len(_executions(h)) == 1


def test_once_schedule_completes(h: Harness) -> None:
    at = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    _pid, _aid, s = _setup(h, kind="once", start_at=at, interval_seconds=None)
    _tick(h, _due(h, s["id"]))
    detail = h.client.get(f"{API}/schedules/{s['id']}").json()
    assert detail["state"] == "completed"
    assert detail["next_run_at"] is None
    # the single occurrence still runs: completing the schedule must not skip it
    assert [o["status"] for o in _occurrences(h, s["id"])] == ["submitted"]
    assert len(_executions(h)) == 1


# ---------------------------------------------------------------------- manual, lifecycle


def test_run_now_uses_the_same_checks_and_records_a_manual_occurrence(h: Harness) -> None:
    _pid, approval_id, s = _setup(h)
    r = h.client.post(f"{API}/schedules/{s['id']}/run")
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "submitted"
    assert r.json()["trigger"] == "manual"
    again = h.client.post(f"{API}/schedules/{s['id']}/run").json()
    assert again["status"] == "skipped"  # overlap: the first run is still queued
    h.client.post(f"{API}/approvals/{approval_id}/revoke", json={"reason": "compromised"})
    _db(h, lambda c: c.execute(update(PipelineExecution).values(status="cancelled")))
    blocked = h.client.post(f"{API}/schedules/{s['id']}/run").json()
    assert blocked["status"] == "blocked"
    assert blocked["reason_code"] == "approval_revoked"


def test_pause_resume_edit_archive(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    paused = h.client.post(f"{API}/schedules/{s['id']}/state", json={"action": "pause"}).json()
    assert paused["state"] == "paused"
    assert paused["next_run_at"] is None
    _tick(h, datetime.now(UTC) + timedelta(days=1))
    assert _occurrences(h, s["id"]) == []
    edited = h.client.patch(
        f"{API}/schedules/{s['id']}",
        json={
            "name": "weekday mornings",
            "timing": {
                "kind": "weekly",
                "time_of_day": "07:00",
                "weekdays": ["mon", "wed"],
                "timezone": "Europe/Berlin",
            },
        },
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["cron_expression"] == "0 7 * * mon,wed"
    assert edited.json()["revision"] == 3
    resumed = h.client.post(f"{API}/schedules/{s['id']}/state", json={"action": "resume"}).json()
    assert resumed["state"] == "active"
    archived = h.client.post(f"{API}/schedules/{s['id']}/state", json={"action": "archive"})
    assert archived.json()["state"] == "archived"
    assert h.client.get(f"{API}/schedules/{s['id']}").status_code == 404
    assert h.client.get(f"{API}/schedules").json()["total"] == 0
    assert h.client.get(f"{API}/schedules", params={"state": "archived"}).json()["total"] == 1


def test_schedules_are_workspace_isolated(h: Harness) -> None:
    _pid, approval_id, s = _setup(h)
    h.as_user("intruder@example.com")
    assert h.client.get(f"{API}/schedules/{s['id']}").status_code == 404
    assert h.client.get(f"{API}/schedules/{s['id']}/occurrences").status_code == 404
    assert (
        h.client.post(f"{API}/schedules/{s['id']}/state", json={"action": "pause"}).status_code
        == 404
    )
    assert h.client.post(f"{API}/schedules/{s['id']}/run").status_code == 404
    assert h.client.patch(f"{API}/schedules/{s['id']}", json={"name": "mine"}).status_code == 404
    assert _schedule(h, approval_id).status_code == 404
    assert h.client.get(f"{API}/schedules").json()["total"] == 0
    h.as_user(DEFAULT_EMAIL)
    assert h.client.get(f"{API}/schedules/{s['id']}").json()["name"] == "nightly"


def test_viewer_can_read_but_not_change_schedules(h: Harness) -> None:
    _pid, _aid, s = _setup(h)
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="viewer")))
    assert h.client.get(f"{API}/schedules/{s['id']}").status_code == 200
    for method, path, body in (
        ("post", f"/schedules/{s['id']}/state", {"action": "pause"}),
        ("post", f"/schedules/{s['id']}/run", None),
        ("patch", f"/schedules/{s['id']}", {"name": "x"}),
    ):
        r = getattr(h.client, method)(f"{API}{path}", json=body)
        assert r.status_code == 403, path
    _db(h, lambda c: c.execute(update(WorkspaceMember).values(role="owner")))
    alerts = _db(
        h, lambda c: c.execute(select(func.count()).select_from(OperationalAlert))
    ).scalar_one()
    assert alerts == 0
