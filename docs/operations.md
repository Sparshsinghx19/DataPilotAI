# Operations: scheduling, monitoring, lineage, quality and alerts (Milestone 7)

Milestone 7 adds the Operations Center (`/operations`) and the processes behind it. Everything in
this document is deterministic. Ordinary operations, which here means scheduling, monitoring,
lineage, quality, alerts, retries and analytics, make **no model call** and consume no inference
tokens.

Code locations:

* Package: `apps/api/app/operations/`
* Routes: `app/api/v1/routes/{operations,schedules,alerts}.py`
* Schemas: `app/schemas/operations.py`
* Models: `app/models/operations.py` and the new columns on `pipeline_executions`
* Migration: `0014`
* UI: `apps/web/src/components/operations/`

## 1. Principles

1. **A schedule never bypasses approval.** A schedule is bound to one approval of one
   version, input snapshot, target, limits and policy context. Every occurrence submits through the
   M6 execution service, so the full approval check runs at submit time and again in the worker.
   * If the approval is expired, revoked or stale, if validation or policy changed, if the input
     changed, or if the principal is no longer a writing member, the schedule is **blocked**.
   * Nothing is renewed, extended or re-bound automatically.
   * To re-authorize, a person creates a fresh approval in the Pipeline Builder, attaches it to the
     schedule and then **resumes** the schedule explicitly.
   * An attached approval must match the schedule's pipeline version, target and input checksum.
     An approval for different data is refused.
2. **Real measurements only.** Every number in the UI comes from persisted run measurements.
   * A value that was not measured is `null` and renders as "—", never as 0.
   * The runner does not measure memory or CPU, so the API reports them as unavailable next to the
     configured limits.
   * A median needs at least 3 samples and a P95 needs at least 20; with fewer samples they are
     not shown.
3. **Real provenance only.** Lineage edges come from approval bindings, runs, outputs and saved
   datasets.
   * A planned dependency is drawn dashed and marked `planned`.
   * A failed run produces nothing downstream.
   * No rename is ever inferred from names.
4. **Monitoring rules are not failure policies.** A rule raises an alert after a run finishes. It
   never changes the run's status; only the plan's own failure policy (M4.1) can stop a run.
5. **Tenant isolation.** Every query is scoped to the workspace. Cross-workspace ids return 404.
   The health view shows component states only: no hostnames, paths, URLs or credentials.

## 2. Scheduling

### Schedule types

| kind | fields | notes |
|------|--------|-------|
| `once` | `start_at` | Becomes `completed` after its occurrence is recorded; that occurrence still runs. |
| `interval` | `interval_seconds` | At least `SCHEDULE_MIN_INTERVAL_SECONDS` (default 300). Anchored at `start_at` or the creation time. |
| `daily` | `time_of_day` | Wall-clock time in `timezone`. |
| `weekly` | `time_of_day`, `weekdays` | Weekdays are stored in canonical order. |
| `cron` | `cron_expression` | Five fields only (croniter). The minimum gap is enforced on the next occurrences. |

All kinds also accept optional `start_at`/`end_at` bounds and an IANA `timezone` (default `UTC`).
`POST /schedules/preview` returns the next occurrences and marks those that fall after the
approval expires (`beyond_approval`).

**DST handling.** Wall-clock kinds are computed on naive local time and converted with
`zoneinfo`:

* A nonexistent local time (spring forward) moves forward by the gap.
* An ambiguous time (fall back) runs once, at its first occurrence.
* Duplicate instants are removed.

### Processes and concurrency

The scheduler is a separate process: `uv run python -m app.operations.scheduler` (`--once` runs a
single tick). It needs PostgreSQL and Redis. It never touches Docker and never runs pipeline code.

Each tick does the following:

1. **Materialize.**
   * Due schedules are locked with `FOR UPDATE SKIP LOCKED`, so several schedulers can run safely.
   * One `pending` occurrence is recorded per due time. `UNIQUE (schedule_id, scheduled_for)`
     makes the record idempotent.
   * `next_run_at` moves past every handled due time. It is never moved earlier than
     `last_run_at`.
2. **Misfire.** Due times older than `SCHEDULE_MISFIRE_GRACE_SECONDS` are handled by policy:
   * `skip` records them as `missed`;
   * `run_latest` runs only the newest one.
   At most `SCHEDULE_MAX_MISSED_RECORDED` missed entries are written per tick, and the walk over
   due times is bounded.
3. **Claim and submit.**
   * A pending occurrence is claimed with a lease (`SCHEDULE_CLAIM_LEASE_SECONDS`), so a crashed
     scheduler's claim is recovered.
   * The occurrence is submitted through `executions.create` with the idempotency key
     `schedule-occurrence:<id>`.
   * `UNIQUE (occurrence_id)` on executions guarantees **at most one run per occurrence**, even
     after a crash between submitting and recording.
4. **Overlap.** If a run of the same schedule is still active, the occurrence is `skipped` with
   reason `overlap` (the only overlap policy).
5. **Monitor sweep** (§4).

Occurrence statuses are `pending`, `submitted`, `skipped`, `blocked`, `missed` and `failed`. Each
records `reason_code`, `reason`, the schedule revision and the approval it was evaluated against.
Edits create a `pipeline_schedule_revisions` row; the history is never rewritten.

**Run now** (`POST /schedules/{id}/run`) records a `manual` occurrence and goes through exactly
the same checks as a scheduled occurrence.

### Lifecycle

| From | Action or condition | To |
|------|---------------------|----|
| `active` | pause | `paused` |
| `active` | approval or input invalid at submit | `blocked`, plus an alert |
| `active` | no further occurrences | `completed` |
| `paused`, `blocked`, `disabled` | resume | `active` (re-checks the approval first; refused with 409 if invalid) |
| any open state | disable | `disabled` |
| any open state | archive | `archived` (read-only; history kept) |

Attaching an approval does not activate a blocked schedule; resuming does. Resuming also resolves
that schedule's open alerts. The **principal** is the user who created or last resumed the
schedule; their writer role is re-checked for every occurrence.

### Mode A and Mode B

* **Mode A (implemented): fixed snapshot.** A schedule always runs the approved input checksum. A
  changed or deleted input blocks it.
* **Mode B (detection only):** `GET /operations/schedules/{id}/candidates` lists newer datasets
  and whether their schema is compatible. It never binds them. Processing new data needs its own
  approval, which is then attached explicitly.

## 3. Measurements

The worker records the following on every run:

* `metrics.timings`: `queue_ms`, `prepare_ms`, `sandbox_ms`, `pipeline_ms` and `publish_ms`.
  `pipeline_ms` is inside `sandbox_ms`.
* `metrics.output_null_counts`, computed from the verified output.
* The persisted columns `input_rows`, `output_rows`, `rejected_rows` and `duration_ms`.

Migration 0014 backfills these columns from the M6 metrics JSON where the values exist.

Overview definitions:

* **Success rate** = succeeded ÷ (succeeded + failed + timed out). Warnings count as succeeded.
  Cancelled, queued and running runs are excluded.
* **Rejection rate** = rejected ÷ input, over runs that measured both.

## 4. Monitoring, alerts and retries

The monitor sweep runs inside the scheduler process:

* Every finished run is evaluated once (`alerts_evaluated_at`).
* Approvals of active schedules that expire within `SCHEDULE_APPROVAL_WARNING_HOURS` raise a
  warning.
* Missing worker heartbeats (`OPERATIONS_HEARTBEAT_STALE_SECONDS`) raise `worker_unavailable`
  when queued work is waiting.
* Retention (`OPERATIONS_RETENTION_DAYS`) removes old resolved alerts and old occurrences.

**Alerts.**

* States are `open`, `acknowledged` and `resolved`. Delivery is in-app only: there are no email,
  chat or third-party notifications.
* A partial unique index allows one unresolved alert per `(workspace_id, fingerprint)`. Repeats
  increase `occurrence_count` and update `last_seen_at`.
* An alert resolves automatically when its condition clears, for example when a later run of the
  same version succeeds, a schedule is resumed or archived, a worker heartbeat returns, or a
  rule is no longer breached.
* Manual resolution needs a note. Viewers can read alerts; writers can acknowledge and resolve them.

Categories:

* Runs: `execution_failed`, `execution_timeout`, `repeated_transient_failure`.
* Schedules: `schedule_blocked`, `approval_revoked`, `approval_expired`, `approval_expiring`,
  `input_unavailable`, `schema_incompatible`, `schedule_skipped`.
* Rules: `quality_threshold`, `empty_output`, `empty_input`, `volume_change`.
* Infrastructure: `worker_unavailable`.

**Monitoring rules** (`/monitoring-rules`, at most `MONITORING_MAX_RULES_PER_WORKSPACE`):

* `rejection_rate`: percentage of input rows rejected.
* `null_percentage`: per column, from output null counts.
* `empty_output` and `empty_input`.
* `volume_change`: input rows compared with the median of the last successful runs of the same
  version. A verdict needs `min_baseline_runs` comparable runs; with fewer, there is no alert.

Thresholds are stored in basis points.

**Retries.** Four different things are never confused:

1. **Infrastructure retry.** The worker re-queues the *same* run after a transient infrastructure
   error. The delay is exponential backoff with 25% jitter (`EXECUTION_RETRY_BASE_SECONDS`, capped
   by `EXECUTION_RETRY_MAX_DELAY_SECONDS`) and is stored as `next_attempt_at`. A run is never
   claimed before that time. There are at most `EXECUTION_MAX_ATTEMPTS` attempts.
2. **User retry** (`POST /operations/executions/{id}/retry`). This creates a *new* run with
   `trigger='retry'` and `retry_of_execution_id`.
   * It is allowed only for transient failure codes, and only if the approval still passes every
     check, the user can write, and no retry is already active.
   * Deterministic failures (invalid approval, changed input, failure policy, limits, pipeline
     errors) explain why a re-run would fail again.
   * `GET` on the same path returns the verdict and the attempt chain.
3. **Scheduled occurrence:** a new run created by a schedule.
4. **New execution:** any other run.

## 5. Lineage

`GET /operations/lineage?kind=dataset|pipeline|version|execution|schedule&id=…&direction=upstream|downstream|both&depth=1..8&fanout=1..25`

Node types:

* `dataset`, including datasets saved from a run (`derived`). A deleted input is rebuilt from the
  approval binding and marked `deleted`.
* `version` and `execution`.
* `output` and `rejected` (unsaved artifacts, marked `expired` after retention).
* `schedule`.

Edge kinds are `input`, `executes`, `produced`, `output`, `rejected`, `triggered` and
`planned_from`; `planned_from` edges carry `planned: true`.

Traversal is bounded at `MAX_NODES` = 150 and `MAX_DEPTH` = 8 with per-node fan-out. Cut points
are listed under `truncated`.

`GET /operations/lineage/columns?pipeline_id&version[&execution_id]` derives column lineage from
the allowlisted operations: renames, selects, casts, fills, trims and row effects. An unknown
operation marks the result `complete: false` rather than guessing. With a run, the output header
is verified against the plan and the null counts are attached.

## 6. Quality and schema drift

* `GET /operations/quality` returns per-run row counts and the rejection rate, top rejection
  reasons, and events. `mixed_series` warns when the points span more than one pipeline version
  or input.
* `GET /operations/schema-changes` lists input schema differences between consecutive runs of a
  pipeline, taken from approval bindings. It returns `{comparisons, runs_observed, changes}`.
  With `comparisons == 0` the UI reports insufficient comparable history instead of "no
  changes".
* `GET /operations/schema-compare` compares a dataset with another dataset and/or with what a plan
  expects, reusing the M6 binding check. The result lists `added` and `missing` columns, type and
  nullability `changes`, and `order_changed`.
* `renames_inferred` is always `false`. Nothing is repaired automatically.

## 7. Analytics and health

* `GET /operations/overview`, `activity` (time buckets), `pipeline-health`, `executions` (history
  with filters, search, sort and pagination) and `performance`.
* `performance` reports stage timings, throughput, bytes, retries and exit reasons, plus the
  configured limits. Measured memory and CPU are reported as unavailable.
* `GET /operations/health` reports database and queue latency, the age of the worker and scheduler
  heartbeats, sandbox readiness and this workspace's stale, undispatched and waiting runs.
* Heartbeat instance ids are hashed and contain no hostnames.

## 8. Configuration

| Setting | Default | Meaning |
|---------|---------|---------|
| `SCHEDULER_POLL_SECONDS` | 15 | Scheduler tick interval |
| `SCHEDULE_MIN_INTERVAL_SECONDS` | 300 | Minimum gap between occurrences (≥ 60) |
| `SCHEDULE_MISFIRE_GRACE_SECONDS` | 300 | Lateness that still counts as on time |
| `SCHEDULE_MAX_MISSED_RECORDED` | 10 | Missed occurrences recorded per tick |
| `SCHEDULE_MAX_PER_WORKSPACE` | 50 | Non-archived schedules per workspace |
| `SCHEDULE_CLAIM_LEASE_SECONDS` | 120 | Lease before a stuck claim is retried |
| `SCHEDULE_APPROVAL_WARNING_HOURS` | 24 | Approval-expiry warning window |
| `OPERATIONS_HEARTBEAT_STALE_SECONDS` | 90 | Heartbeat age that counts as unavailable |
| `OPERATIONS_RETENTION_DAYS` | 180 | Retention of resolved alerts and old occurrences |
| `MONITORING_MAX_RULES_PER_WORKSPACE` | 50 | Rule cap |
| `EXECUTION_RETRY_BASE_SECONDS` | 15 | Infrastructure retry backoff base |
| `EXECUTION_RETRY_MAX_DELAY_SECONDS` | 600 | Backoff cap |

## 9. Running locally

`scripts/start-dev.ps1` prints the commands to run, each in its own terminal:

1. PostgreSQL and Redis (`docker compose up -d postgres redis`).
2. Migrations.
3. The API.
4. The worker.
5. The scheduler.
6. The web app.

The scheduler needs no Docker socket. The runner image `datapilot-runner:1` is used only by the
worker.

## 10. Verification (2026-12-04)

**Automated checks.**

* Backend: `tests/operations` (55 tests) covers:
  * schedule calculation, including DST;
  * concurrency, crash and lease recovery, overlap, misfire, and once schedules;
  * the six approval-invalidation paths, re-authorization and isolation;
  * monitoring, alerts and rules, retries, lineage, column lineage, quality and health.
* CORS preflight tests cover every new write endpoint.
* The full suite gives 1101 passed. The Docker isolation suite (31 tests) was re-run because the
  worker changed.
* Frontend: vitest covers formatters, the lineage layout, visibility-aware polling, the alert
  actions, the schedule form preview, the overview's unmeasured values and the retry detail.

**Live run.** Migration 0014 was applied to a backed-up development database, and its upgrade,
downgrade and re-upgrade were checked with the data preserved. A real API, worker (Docker runner)
and scheduler then ran these scenarios:

* manual run with stage timings;
* `once` schedule fired by the scheduler;
* run now;
* revocation, which blocks the schedule and raises an alert, followed by a refused resume, then a
  fresh approval, an explicit resume and automatic resolution of the alert;
* a deterministic failure that is refused for retry;
* lineage through a saved output, and column lineage;
* a rejection-rate rule that alerts without changing the run;
* cross-tenant 404s;
* health with no leaked details;
* zero LLM usage events after planning.

The live run found and fixed one bug: a `once` schedule skipped its own occurrence.

**Browser.** 35 checks passed in headless Chrome on the built app, covering every tab, the
Pipeline Builder, the dataset integrations and a mobile width.

### Refinement (2026-12-05)

Isolated test account, API, worker and scheduler.

* **Quality scenario.** A 1,000-row sales file in which 100 `Sale_Date` values are not dates was
  planned with an explicit requirement: cast, reject invalid records, drop one column, change
  nothing else, reject and continue.
  * The run gave 1,000 rows in, 900 out and 100 rejected (10%), with 14 columns going to 13. The
    run succeeded.
  * The rejection reason was "cannot cast Sale_Date to date" (100).
  * A 5% rejection-rate rule scoped to that pipeline raised a warning. The run status was
    unchanged.
  * The alert was acknowledged. Resolving it without a note was refused, and resolving it with a
    note worked.
  * The dataset checksum was unchanged.
* **UI changes.**
  * Pipelines that share a name are labelled with version, creation time and short id in
    selectors.
  * Monitoring rules state the exact pipeline they apply to.
  * The binding view separates schema compatibility from dataset authorization: a
    registered-dataset plan still runs only on its own dataset.
* **Leftover test schedule.** A daily schedule left active by an earlier verification account
  (`a3a3083a…`) was archived through the schedule API. The test accounts' other schedules had
  already completed.

**Unreadable-response incident (unresolved).** The Execution Workspace showed "The API returned
an unreadable response." for request ids `8ee8010e…` and `4d38279a…`. These ids could not be
correlated: the API logged to its console only, and no log file was kept.

Reproduction did not show the error. In a review-required pipeline with no artifact, approval or
run, and in a completed pipeline, every API response observed by a real browser was JSON, and
none failed mid-body. Every GET route was also probed in-process.

One client defect was found and fixed: a request aborted or timed out *while its body was being
read* was reported as an unreadable response. `apiRequest` now reports this as
`aborted`, `timeout` or `network_error`, and only a body that arrived and is not JSON as
`invalid_response` (`src/lib/api/client.test.ts`). This is a plausible cause of the incident,
but not a confirmed one. If it recurs, keep the API log
(`uvicorn ... 2>&1 | Tee-Object api.log`) and the request id.

### Final regression and checkpoint (2026-12-06)

Three kinds of evidence are kept apart below: checks run on 2026-12-06, results the user verified
by hand, and results reported by earlier sessions. Versions checked against the source: validator
1.4.0 (`app/validation/__init__.py`), intelligence 1.1.0 (`app/intelligence/models.py`), compiler
1.2.1 (`app/compiler/analysis.py`). No code changed on 2026-12-06; only documentation.

**Automated checks run on 2026-12-06** (`scripts/verify.ps1`, exit 0, plus vitest):

| Check | Result |
|-------|--------|
| ruff lint / format | passed / 231 files already formatted |
| mypy (strict) | no issues in 143 source files |
| pytest | 1185 collected: **1129 passed, 56 skipped, 0 failed, 0 xfail** (498.7 s) |
| Web typecheck / lint / build | passed / passed (no warnings) / passed (12 static pages) |
| vitest (`npm test`, not part of verify.ps1) | 14 files, **98 passed**, 0 failed |
| `docker compose config` | passed |

The 56 skips are all opt-in real-service tests (`DATAPILOT_INTEGRATION=1` was not set):

* 26 in `tests/compiler/test_failure_policies.py` and 24 in `tests/compiler/test_sql_integration.py`
  need PostgreSQL (the generated SQL target against a live server);
* 1 in `tests/knowledge/test_embeddings.py` downloads the real embedding model;
* 4 in `tests/test_integration_quotas.py` and 1 in `tests/test_integration_readiness.py` need
  live PostgreSQL and Redis.

The four Docker-runner tests in `tests/execution/test_sandbox.py` (isolation probe: network and
DNS blocked, non-root, read-only, limits) are not skipped when Docker and the
`datapilot-runner:1` image are available. They ran and passed in this run. The full opt-in Docker
isolation suite (31 tests) was not re-run: nothing in the execution boundary
(`app/execution/`, `infra/runner/`) has changed since it last passed (M7, 2026-12-04).

The production build contains `http://localhost:8000` as its API base URL and no reference to the
temporary test API (`:8010`).

**User-verified manual results** (the user, in the normal workspace; not re-run here):

* Dataset ingestion and profiling; manual and automatic scheduled execution; overdue one-time
  schedule recovery; execution metrics; dataset, pipeline and historical column lineage; schema
  comparison; pipeline-specific monitoring rules; the registered-dataset authorization message.
* Approval revocation blocks the scheduled run and raises a critical alert automatically.
* Validator 1.4.0 accepts the previously blocked pipeline; human approval and isolated
  execution work.
* Quality test: dataset `sales_quality_test` (1,000 rows, 14 columns), pipeline
  `sales_quality_test_output_pipeline` v1, spec hash `8e39b41fa2e1`, failure policy reject and
  continue.
  * Completed with 1,000 rows in, 900 out and 100 rejected (10%). 0 rows were filtered and 0
    deduplicated. The output has 13 columns (82.7 KB).
  * Two runs took 1.6 s and 2.9 s. The rejection reason was "cannot cast Sale_Date to date".
  * Intelligence analysed all 1,000 rows in about 60 ms with no model call. It found 100 invalid
    dates (10%) and recommended a conversion that still needs an explicit decision.
  * A 5% rejection-rate rule scoped to the pipeline raised a warning with remediation guidance.
    The run stayed successful.

**Reported by earlier sessions** (not re-run): the M7 live scenarios A-J and 35 browser checks
(§10 above), and the 2026-12-05 isolated quality scenario, including alert acknowledgement and
resolution with a required note.

**Environment cleanup.** A scheduler process left running by the 2026-12-05 test stack (poll 5 s,
orphaned) was stopped. The user's API (:8000), web (:3000), worker and scheduler were left running.
No schedule of a test account is active: `a3a3083a…` is archived and the others are completed.
User schedules, datasets, pipelines, runs, alerts and the database volumes were not changed.

**Not verified:** the opt-in PostgreSQL SQL-target and quota/readiness integration tests in this
run; external notifications, Mode B execution and memory/CPU measurement (not implemented); a
production deployment (M8). The unreadable-response incident remains unresolved (see above).

## 11. Limitations

* Only Mode A scheduling runs data. Mode B only detects newer candidate datasets.
* There are no external notifications (email, Slack, webhooks) and no Prometheus/Grafana export.
* Memory and CPU are not measured by the runner.
* Schedules run only managed pandas executions, like M6.
* Alert evaluation runs in the scheduler process: with no scheduler running, no alerts are
  raised.
