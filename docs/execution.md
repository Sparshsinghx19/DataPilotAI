# Pipeline execution (Milestone 6)

Status: implemented on `feat/pipeline-execution` (uncommitted at the time of writing; see
[implementation-roadmap.md](implementation-roadmap.md)). Managed execution covers the **pandas**
target only. Every target still compiles and packages for external execution.

DataPilot runs an approved pipeline version on an authorised dataset. Five things are true of
every managed run:

- The code is the deterministic M4 compiler output, never LLM-generated or user-written.
- A person approved this exact configuration.
- The approval was re-checked when the run was submitted and again just before it started.
- The code ran in an isolated runner, not on the API host.
- No model was called.

## 1. Request flow

```mermaid
sequenceDiagram
    participant U as User (browser)
    participant A as API
    participant P as PostgreSQL
    participant Q as Redis (RQ)
    participant W as Worker
    participant S as Runner container
    U->>A: POST /pipelines/{id}/versions/{v}/binding (dataset)
    U->>A: POST /approvals {target, dataset_id, confirm: true}
    A->>A: readiness + binding + artifact integrity checks
    A->>P: insert pipeline_approvals (all bindings)
    U->>A: POST /executions (Idempotency-Key)
    A->>A: re-check approval (shallow), quotas
    A->>P: insert pipeline_executions (queued), commit
    A->>Q: enqueue exec-<id> (payload: execution id only)
    W->>Q: dequeue
    W->>P: claim queued→preparing (conditional update)
    W->>W: deep re-check: package hash + zip structure, deterministic recompile, input re-hash
    W->>S: tar on stdin: pipeline.py, datapilot_runtime.py, inputs/<name>.csv
    S-->>W: tar on stdout: result.json, output.csv, rejected.csv
    W->>W: verify output contract (header = plan output columns, counts = summary)
    W->>P: publish outputs (object storage), metrics, events; terminal state
    U->>A: GET /executions/{id} (polling every 2 s until terminal)
```

The API never runs pipeline code and never talks to Docker. Only the worker holds Docker access.
The worker is privileged infrastructure: deploy it on a dedicated host, never next to
tenant-facing services.

## 2. Approval

`POST /api/v1/pipelines/{id}/versions/{v}/approvals` with `{"target": "pandas", "dataset_id": ...,
"confirm": true}`. The request is refused unless all of these hold:

- The version is valid, `requires_review` is false, and the latest validation report is current
  (not stale) with outcome `ready_for_approval`. Otherwise: `409 not_ready_for_approval`.
- The target supports managed execution. Otherwise: `422 managed_execution_unsupported`.
- The sandbox passes its health check. Otherwise: `503 execution_unavailable`.
- The binding to the dataset is compatible. Otherwise: `409 binding_incompatible`.
- The compiled artifact passes its integrity check. Otherwise: `409 artifact_integrity_error`.
- The dataset file still matches its checksum. Otherwise: `409 dataset_integrity_error`.

Before approval, the Execution Workspace shows the effective configuration: version, target,
dataset, current report, failure policy, and every limit from `GET /executions/capabilities`.
Those limits are built by the same `Limits.from_settings` the approval records, and a test
asserts that both match. The workspace also shows the approval validity period. It never shows
hard-coded values. Approving compiles the pandas package if needed and verifies it, so there
is no separate compile step. Disabled actions list the next required step.

An approval records these bindings:

- the version, its spec hash and the artifact id;
- the package sha256, the target, and the compiler and validator versions;
- the validation report id and a digest of the report;
- the policy-context hash (which includes reviewer resolutions);
- the dataset id, its checksum and the binding document;
- the resource limits and the failure policy;
- the approver and the approval time.

**Expiry and reuse.** An approval is valid for `EXECUTION_APPROVAL_TTL_HOURS` (default 168). It
may authorise several runs until it expires or is revoked
(`POST /approvals/{id}/revoke`). If any binding no longer matches, the approval becomes `invalid`
and lists the reasons. Examples: a newer report, a changed policy context, a recompiled artifact,
a modified dataset, or the approver losing workspace access.

**Re-checks.**
- At submission (shallow): every binding is compared with current state.
- Before the run (deep, worker):
  - the package bytes are re-hashed, and their zip structure and manifest are verified (no
    traversal, links, encryption or unexpected files);
  - the spec is recompiled deterministically, and the code must be byte-identical;
  - the input file is re-hashed against the approved checksum.

Any failed re-check ends the run with `approval_invalid`, and no code runs.

### Review resolutions

Some `review` findings only need a person to confirm an inference. The allowlist is
`preservation_scope_inferred`, `untraced_value_change` and `untraced_destructive_step` (see
`RESOLVABLE` in `app/validation/engine.py`). For these, a workspace member can record a
resolution with a note:

```
POST /pipelines/{id}/versions/{v}/review-resolutions {fingerprint, note}
```

A resolution never edits the plan. On the next validation, the matching finding becomes `info`.
Resolutions feed the policy-context hash, so adding one invalidates older reports and approvals.

Some findings can never be resolved:
- blocking findings;
- `requires_review` (a weakened policy-backed constraint);
- review findings outside the allowlist, such as `not_parsed` or `filter_instead_of_validation`.

Each fingerprint is the sha256 of the issue code, path and evidence. A resolution only matches
the exact finding it was recorded for.

## 3. Runtime binding

`POST /pipelines/{id}/versions/{v}/binding {dataset_id}` compares the plan's declared input schema
with the dataset. The response lists matched, missing and additional columns, column order, and a
per-column type status. The statuses are:

- `compatible`;
- `runtime_check`: a string column must parse to the declared type at run time, and rows that
  fail are handled by the plan's rules;
- `incompatible`.

DataPilot never guesses a mapping. A renamed, missing or additional column makes the binding
incompatible. Registered plans run only on their planned dataset (`dataset_plan_mismatch`
otherwise). Schema-only plans are bound at approval time, so the stored plan and its hash never
change. Size limits (`EXECUTION_MAX_INPUT_*`) are part of the binding.

## 4. Isolation

### Docker runner

The runner image is `datapilot-runner:1` (`infra/runner/Dockerfile`):
- python 3.12-slim with pinned pandas and numpy;
- uid 10001;
- a stdlib-only entrypoint, `apps/api/app/execution/sandbox_runner.py`.

Build it once:

```
docker build -t datapilot-runner:1 -f infra/runner/Dockerfile apps/api/app/execution
```

Each run gets a fresh container with these flags:
- `--pull never`, `--network none`, `--ipc none`, `--read-only`;
- `--cap-drop ALL`, `--security-opt no-new-privileges`, `--user 10001:10001`;
- `--pids-limit`, `--memory` with equal `--memory-swap` (no swap), and `--cpus`;
- `--ulimit nofile=256:256`, `--ulimit core=0:0`;
- a tmpfs `/work` sized by `EXECUTION_TMPFS_MB`, and a `noexec` tmpfs `/tmp`;
- no volumes, no Docker socket, and no environment besides the limits.

Inputs arrive as a tar on stdin. The runner accepts exactly `pipeline.py`,
`datapilot_runtime.py` and `inputs/<name>.csv`: regular files only, no duplicates. Results leave
as a tar on stdout, bounded by `EXECUTION_MAX_OUTPUT_BYTES`. The worker parses that tar with a
strict allowlist and a size budget.

After every run, the worker:
- checks whether the container was OOM-killed;
- enforces the wall-clock deadline (`EXECUTION_TIMEOUT_SECONDS`) and kills the container on
  expiry;
- removes the container.

Every 30 s, a maintenance loop removes orphaned containers that carry the
`org.datapilot.sandbox=1` label.

### Fail-closed behaviour

If the image is missing, carries the wrong runner-version label, or Docker is unreachable, the
capabilities report says managed execution is unavailable. In that state, approval returns `503`,
and queued runs fail with `infrastructure_unavailable` after bounded retries. Nothing ever falls
back to running on the API host.

`EXECUTION_SANDBOX=process` runs the same runner as a local subprocess. It exists for unit tests
and development only, and production configuration refuses it. `EXECUTION_SANDBOX=disabled`
turns managed execution off.

### Synthetic validation

M5 synthetic pandas runs now use the same sandbox, with tighter `synthetic_limits()`. Without an
available sandbox, they are reported as `unavailable`, never silently passed. Validator 1.2.0
recorded the isolation used in each run's `detail`.

## 5. State machine and dispatch

The states are `queued`, `preparing`, `running`, `cancelling`, `succeeded`,
`succeeded_with_warnings`, `failed`, `cancelled` and `timed_out`.

- Terminal states are final. Every update is conditional on the current status
  (`app/execution/states.py`).
- **Durable dispatch.** The row is committed first, then enqueued as job `exec-<id>`. If Redis is
  down, the row stays `queued` with `enqueued_at` NULL, and the maintenance loop dispatches it
  later.
- **Idempotency.** Claiming is a conditional `queued→preparing` update, so a duplicate delivery
  does nothing. `Idempotency-Key` on submission returns the existing run (`200`) for the same
  approval, or `409` when the key was used for a different one.
- **Recovery.** A run whose heartbeat is older than `EXECUTION_STALE_AFTER_SECONDS` goes back to
  the queue while attempts remain (`EXECUTION_MAX_ATTEMPTS`). After that it fails with
  `internal_error`. Infrastructure exit codes (125–127) and storage outages count as transient.
- **Cancellation.** A queued run is cancelled immediately. A running run moves to `cancelling`;
  the worker polls for it, kills the container and publishes nothing.

## 6. Failure policies and outputs

The generated package applies all four spec 1.1 failure policies and the legacy 1.0
`max_rejected_ratio` model. The arithmetic is in basis points, as in docs/compiler.md.

- `reject_and_fail_above_threshold` and `strict` publish nothing when triggered. The run fails
  with `failure_policy_triggered` and records the diagnostic counts.
- `reject_and_warn` above the threshold ends as `succeeded_with_warnings`.

On success, the worker checks the output contract:
- the header equals the plan's output columns;
- the row counts match the runtime summary.

Only then does it store `output.csv`, plus `rejected.csv` when the plan keeps rejected rows, in
object storage under the workspace. Outputs count toward the storage quota. They are purged after
`EXECUTION_OUTPUT_RETENTION_DAYS`; downloads then return `410 outputs_expired`.

Each run records these metrics:
- rows: input, output, rejected, filtered and deduplicated;
- the rejection rate in basis points, per-step rejection reasons, and a row reconciliation flag;
- columns removed, renamed and retyped, taken from the approved plan;
- sandbox and pipeline time, input and output bytes;
- the runner image id;
- `llm_calls: 0`.

Rejected records can be browsed with reason and step facets (`/rejected`). Each shows the
original row number and record. Record values appear only in tenant-scoped API responses and
files, never in logs, queue payloads or error telemetry.

`POST /executions/{id}/save-dataset` registers the output as a new dataset. The new dataset
carries `datasets.source_execution_id` as provenance, and the call is idempotent per execution.

## 7. Capability matrix

| Target | Compilation | Synthetic validation | Runtime verified | Managed execution | External execution |
|---|---|---|---|---|---|
| pandas | yes | sandboxed runs against the independent oracle | yes (Docker runner, tests and live runs) | **yes** (when the sandbox is available) | yes (package) |
| sql | yes | isolated PostgreSQL when `VALIDATION_SQL_URL` is set | yes (PostgreSQL 17 tests) | no | yes (package + psql) |
| pyspark | yes | compile-only | **no** | no | yes (package; unverified by DataPilot) |
| yaml | yes | round-trip | n/a | no | yes (orchestrator) |

`GET /executions/capabilities` reports this matrix together with the sandbox's live health.

## 8. API

| Method | Path | Notes |
|---|---|---|
| GET | `/executions/capabilities` | Sandbox health, target matrix, limits |
| POST | `/pipelines/{id}/versions/{v}/binding` | Expected vs actual columns |
| POST/GET | `/pipelines/{id}/versions/{v}/review-resolutions` | Allowlisted review findings only |
| POST/GET | `/pipelines/{id}/versions/{v}/approvals` | `confirm: true` required; rate bucket `execute` |
| GET | `/approvals/{id}` | Current state and invalid reasons |
| POST | `/approvals/{id}/revoke` | |
| POST | `/executions` | `202`; `Idempotency-Key` header; rate bucket `execute`; quotas |
| GET | `/executions?pipeline_id&offset&limit` | History, newest first |
| GET | `/executions/{id}` | Status, metrics, warnings, provenance |
| POST | `/executions/{id}/cancel` | `409` when already terminal |
| GET | `/executions/{id}/logs` | Lifecycle events (no record values) |
| GET | `/executions/{id}/output`, `/output/download` | Paged preview; integrity-checked download |
| GET | `/executions/{id}/rejected`, `/rejected/download` | Reason/step filters and facets |
| POST | `/executions/{id}/save-dataset` | Provenance-linked dataset |

These endpoints follow the platform rules:
- They need a session. Unsafe methods pass the CSRF and Origin check.
- Viewers can read but cannot approve, revoke, run, cancel or save.
- Another workspace's resources return `404`.

Quotas and limits:
- `EXECUTION_MAX_CONCURRENT_PER_WORKSPACE` active runs per workspace (`403 quota_exceeded`);
- a global queue cap, `EXECUTION_MAX_QUEUED_GLOBAL` (`503`);
- the storage quota;
- the `RATE_LIMIT_EXECUTE_*` rate limits.

## 9. Running locally (Windows)

```
docker compose up -d                       # PostgreSQL + Redis
docker build -t datapilot-runner:1 -f infra/runner/Dockerfile apps/api/app/execution
cd apps/api
uv run alembic upgrade head                # 0013 adds execution tables
uv run uvicorn app.main:create_app --factory --reload
uv run python -m app.execution.worker      # second terminal; --burst drains the queue and exits
uv run python -m app.operations.scheduler  # third terminal (M7): schedules, alerts, retention
cd ../web && npm run dev
```

Since M7 the worker also:

* records stage timings (`metrics.timings`), output null counts and the persisted
  `input_rows`/`output_rows`/`rejected_rows`/`duration_ms` columns;
* re-queues transient infrastructure failures with exponential backoff and jitter
  (`next_attempt_at`, `EXECUTION_RETRY_BASE_SECONDS`, `EXECUTION_RETRY_MAX_DELAY_SECONDS`);
* writes a heartbeat used by the Operations Center health view.

Scheduling, retries and alerts are documented in `docs/operations.md`.

The worker uses RQ's `SimpleWorker` with a timer-based death penalty, so it runs on Windows
without `fork`. A maintenance thread handles recovery, deferred dispatch, orphaned-container
cleanup and retention every 30 s.

## 10. Verification (2026-12-03)

Live runs used the real API, worker, PostgreSQL, Redis, Docker Desktop runner and Ollama
`qwen3.5:4b` (used for planning only).

**Scenario A: sales_data, 1,000 × 14.** The user accepted Sale_Date→date and the removal of
Region_and_Sales_Rep, and rejected the optional Discount range.
- Result: succeeded with 1,000 rows × 13 columns, 0 rejected, rows reconciled, and saved as a
  dataset with provenance.
- `llm_calls: 0`. Workspace AI usage was identical before and after the run.
- Timing: submit-to-terminal 1.66 s; sandbox 1.19 s; pipeline 0.69 s.
- The first attempt exposed a defect, fixed in validator 1.2.1. Decision summaries such as
  "Rejected: Enforce Discount between 0 and 1" were read back as text. The planner then
  authorised unrequested row rejection, and the validator demanded the rejected rule.

**Scenario B: schema-only plan bound to a 200-row dataset.** Succeeded with 180 output rows and
20 rejected rows (reason facets were correct).

**Scenario C: `reject_and_fail_above_threshold` at 5 % with 10 % invalid rows.** Failed with
`failure_policy_triggered` ("20 of 200 rows rejected; the limit is 10"). No output was published,
and the output request returned `404`.

**Scenario D: approval refusals.**
- An incompatible dataset (an additional column) returned `409 binding_incompatible`.
- The SQL target returned `422 managed_execution_unsupported`.
- A revoked approval returned `409 approval_invalid`.

**Scenario E: cancellation before start.** The run ended as `cancelled`. No orphaned containers
remained.

Plans whose validation did not reach `ready_for_approval` were refused approval
(`409 not_ready_for_approval`):
- a model that filtered instead of rejecting (`filter_instead_of_validation`);
- an unparsable requirement (`not_parsed`).

Automated tests:
- `tests/execution/`, which covers the API, worker, state machine, failure modes, package
  verification and runner refusals;
- Docker integration tests (`DATAPILOT_INTEGRATION=1`). They probe isolation: network and DNS
  blocked, uid 10001, no Docker socket, no secrets, read-only root filesystem, `CapEff` 0 and
  `NoNewPrivs` 1. They also cover memory, timeout, pids and output-size limits, cancellation, and
  the policy cases run through Docker;
- the frontend `execution-workspace.test.tsx`.

**Refinement re-check (validator 1.2.2, 2026-12-03).** The stored Scenario A plan was checked
again:
- The 1.2.1 report was reported stale ("the validator was upgraded"). It had held three
  constraints with the id `REQ-1`.
- Its approval became `invalid`, and submitting with it returned `409 approval_invalid`.
- Re-validation gave `ready_for_approval`: 8/8 requirements satisfied, every id unique
  (`CLR1-1`, `CLR2-1`, `DEC-reject-validate_range-Discount`, `REQ-1`…`REQ-5`), and pandas
  synthetic tests passed.
- A new approval recorded exactly the limits the workspace showed. Its run succeeded:
  1,000 → 1,000 rows, 0 LLM calls, sandbox 1.16 s.
- Version skew also failed closed. A worker started before the upgrade, still on validator
  1.2.1, claimed one run and failed it with `approval_invalid`; it executed nothing.
  Restart workers after upgrading.

**Manual browser verification (user, 2026-12-03).**
- Passed for a spec 1.1 pipeline and for a historical spec 1.0 pipeline: validate, approve,
  run, output preview, and save as dataset.
- Each run produced 1,000 × 13 with 0 rejected records in about 1.3 s, on validator 1.3.0 and
  compiler 1.2.1.
- The CORS preflight succeeds.
- Not exercised in the browser: a run that triggers a failure threshold, and cancelling a
  running job. Both are covered by integration tests and scenarios C and E.

## 11. Limitations and risks

- A container is not a hard multi-tenant security boundary against kernel exploits. For hostile
  multi-tenant production, run workers on dedicated hosts or VMs, or use gVisor or Kata
  (`--runtime`). Today, the generated code is deterministic compiler output over allowlisted
  operations, which narrows the attack surface to the runtime and pandas parsing the CSV.
- The worker needs Docker access, which is root-equivalent on the host. Isolate the worker host
  and never expose its Docker daemon.
- Inputs are CSV datasets in object storage only. There are no database sources or destinations
  for managed runs, and no network inside the sandbox.
- Outputs are bounded by the size limits. Very large datasets need the planned Spark path, which
  is not managed.
- Scheduling, monitoring dashboards and alerting are M7.
