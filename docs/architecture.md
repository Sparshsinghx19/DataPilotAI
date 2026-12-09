# DataPilot AI — Architecture

Status legend: **[Implemented]** exists in the code today; **[Planned]** is the agreed design
for a later milestone and may change. Milestone numbers refer to
[implementation-roadmap.md](implementation-roadmap.md).

> **Product target: public multi-tenant SaaS** (D23). Authentication, workspace isolation,
> tenant-scoped vectors, object storage, quotas and production deployment are specified in
> [saas-architecture.md](saas-architecture.md) and delivered in M2.5 before M3. Where this
> document describes single-user local behaviour, the SaaS design takes precedence.
>
> **Enterprise deployment objective** (D42, 2026-11-28). The ultimate product goal is private
> enterprise deployment alongside the public SaaS edition, from **one codebase** with three
> modes: (1) cloud SaaS with approved dataset/document uploads; (2) privacy-first planning from
> schemas and sanitized metadata without raw data uploads (implemented in M3, D43-D45); (3) fully
> self-hosted enterprise deployment with private storage, retrieval, LLM inference and execution
> (M9). LLM provider, object storage, vector store and (from M6) execution stay behind
> deployment-agnostic Protocols chosen by `Settings`; M4-M8 must keep generated code portable
> (no cloud-only services in specs or compiled code), execution runnable on a local/private
> worker, and every external dependency replaceable by a self-hosted equivalent.

## 1. System overview

```mermaid
flowchart LR
    user([Data engineer / analyst])

    subgraph presentation[Presentation]
        web[Next.js web app<br/>apps/web]
    end

    subgraph application[Application — apps/api]
        api[FastAPI API<br/>routes · services · schemas]
        ai[AI layer<br/>RAG · LangGraph workflows<br/>LLM provider abstraction]
        pipe[Pipeline layer<br/>spec models · validators · compiler]
    end

    subgraph execution[Execution]
        worker[RQ worker process]
        sandbox[[Restricted Docker sandbox]]
    end

    subgraph data[Data]
        pg[(PostgreSQL)]
        redis[(Redis)]
        chroma[(ChromaDB)]
        files[(File / object storage)]
    end

    llm{{LLM provider}}
    obs[Prometheus · Grafana]

    user --> web -->|HTTPS JSON| api
    api --> pg
    api --> redis
    api --> ai --> chroma
    ai --> llm
    api --> pipe
    api --> files
    redis -->|approved jobs| worker --> sandbox
    sandbox --> files
    worker --> pg
    api -.metrics.-> obs
    worker -.metrics.-> obs
```

| Component | Status |
|-----------|--------|
| Next.js shell, navigation, system status, dataset management UI | [Implemented] M0, M1 |
| FastAPI app factory, settings, logging, error envelope, health probes | [Implemented] M0 |
| PostgreSQL + Redis (Compose), engine/client wiring, readiness checks | [Implemented] M0 |
| ORM models, Alembic migrations, session management, CSV ingestion API, storage | [Implemented] M1 |
| Document ingestion (PDF/MD/TXT), chunking, Sentence Transformers embeddings, ChromaDB, retrieval | [Implemented] M2 |
| OpenAI-compatible LLM client, grounded answers with validated citations, conversations, `/knowledge` UI | [Implemented] M2 (live-LLM citation and PostgreSQL verification pending) |
| Pipeline planning workflow (LangGraph), spec models, clarification-first planning | [Implemented] M3 / M3.1 |
| Deterministic compiler (pandas, PostgreSQL SQL, PySpark compile-only, YAML), artifacts and packages, code workspace UI ([compiler.md](compiler.md)) | [Implemented] M4 |
| Validation engine | [Planned] M5 |
| RQ worker, Docker sandbox, approvals | [Planned] M6 |
| Prometheus/Grafana | [Planned] M7 |

## 2. Architectural decisions

### Decision log

| # | Decision | Rationale | Milestone |
|---|----------|-----------|-----------|
| D1 | Monorepo: `apps/api` + `apps/web`, no JS workspace tooling | Two apps in different languages; nothing shared at build time | M0 |
| D2 | One modular FastAPI app; separate worker process later, same codebase | Avoids premature microservices; worker reuses spec/compiler code | M0 |
| D3 | `create_app(settings)` factory, run with `uvicorn --factory` | Config validation off import path; tests build apps with explicit settings | M0 |
| D4 | Async SQLAlchemy 2.x with `asyncpg` | API is I/O-bound (DB, LLM calls). `asyncpg` works with Windows' default event loop, unlike psycopg async | M0 |
| D5 | uv for Python dependency management (`uv.lock`), Python 3.12 pinned | Fast reproducible installs; 3.12 has the broadest wheel support for the planned ML/Spark stack | M0 |
| D6 | Browser calls the API directly with an explicit CORS allowlist | Simple, supports large uploads later; no BFF needed yet. Revisit with auth (cookies, `allow_credentials`) | M0 |
| D7 | Uniform error envelope `{"error": {code, message, request_id, details}}`; success returns the resource directly | Predictable client handling; request IDs correlate UI errors with logs | M0 |
| D8 | Pure-ASGI request middleware (request ID, access log, last-resort 500) | Safe for streaming responses (LLM token streaming in M2) | M0 |
| D9 | Structured JSON logs via stdlib `logging` + small formatter | No extra dependency; uvicorn logs routed through the same handler | M0 |
| D10 | Liveness never checks dependencies; readiness checks Postgres + Redis concurrently with per-check timeout, returns 503 when not ready | Orchestrators must not restart the API because a dependency is down | M0 |
| D11 | Next.js 16 defaults kept: Turbopack, Cache Components, Partial Prefetching | Framework defaults for new apps; all current routes are static | M0 |
| D12 | shadcn/ui (radix base) for UI primitives | Owned, editable components; consistent tokens for later modules | M0 |
| D13 | LLM proposes a structured spec; a deterministic compiler emits code from allowlisted operations | Generated code is never the execution mechanism; security reviewable | Design |
| D14 | Compose binds Postgres/Redis to 127.0.0.1 and requires passwords from `.env` | No committed credentials; services not exposed on the LAN | M0 |
| D15 | Declarative Base with PostgreSQL naming conventions; Alembic with asyncpg and NullPool; relative storage keys | Consistent constraint naming; avoids pool competition during migrations; decouples database records from filesystem paths | M1A |
| D16 | PostgreSQL holds canonical chunks; ChromaDB is a rebuildable index with deterministic `uuid5` chunk ids | Re-indexing is idempotent (no duplicate vectors); the index can be rebuilt from the database; citations resolve from canonical text | M2 |
| D17 | Single-lock in-process ingestion runner plus startup reconciliation of interrupted documents | One local Chroma writer; no queue needed before M6; documents left `processing` by a restart become `failed` with `processing_interrupted` | M2 |
| D18 | LLM reached through an OpenAI-compatible provider abstraction using `httpx2`; no vendor SDK in services | Works with Ollama and hosted endpoints by config (`LLM_BASE_URL`); one place for retries, timeouts, error mapping | M2 |
| D19 | Citations are validated server-side; unknown markers are removed; an answer without a valid citation becomes `insufficient_context` | Model output is not trusted; sources come from server metadata. Trade-off: small models that skip `[Sn]` markers are withheld | M2 |
| D20 | Custom-header CSRF guard (`X-DataPilot-Client: web`) enforced in ASGI middleware before body parsing, together with per-route body-size limits | Rejects cross-site form posts before large uploads are read; no auth exists yet | M2 |
| D21 | SQLite in unit tests via `JSON().with_variant(JSONB, "postgresql")` | Unit tests need no Docker; production keeps JSONB | M2 |
| D22 | Local service hosts default to `127.0.0.1`, not `localhost` (Postgres, Redis, Ollama) | On Windows `localhost` resolves to `::1` first; Compose publishes on IPv4 only, and a refused IPv6 connect costs ~2 s of SYN retries, which exceeded the 2 s readiness/connect timeout (readiness 503, endpoint 500s, Alembic `WinError 1225`) | M2 |
| D23 | Product target is a public multi-tenant SaaS; every resource is owned by a workspace; M2.5 (SaaS Foundation) precedes M3 | Public deployment for real users; isolation must exist before pipelines add more tenant data. Design: [saas-architecture.md](saas-architecture.md) | M2.5 |
| D24 | First-party auth in FastAPI: argon2id passwords, opaque server-side sessions (hashed) in an httpOnly `SameSite=Lax` cookie; OIDC added later behind the auth service | Single enforcement point, instant revocation, no per-MAU vendor cost or user-sync; managed IdP reconsidered when enterprise SSO is required | M2.5 |
| D25 | Workspace RBAC (owner/admin/member/viewer) enforced by dependencies and services; cross-tenant access returns 404; PostgreSQL RLS as defence in depth before launch | Four roles need no policy engine; 404 prevents id enumeration | M2.5 / P1 |
| D26 | `workspace_id` required in the `VectorStore` Protocol and denormalized on chunks/messages; retrieval re-validates by workspace | Isolation cannot be forgotten by a caller; vector and SQL layers must both agree | M2.5 |
| D27 | Production vectors move to pgvector behind the existing Protocol; Chroma remains for development | Local Chroma is single-writer (blocks replicas and workers); pgvector gives transactional consistency, SQL tenancy, RLS and one fewer service | P1 |
| D28 | `ObjectStorage` Protocol (local / S3-compatible) with server-generated `ws/{workspace_id}/…` keys; ingestion moves to the RQ worker | Replicas need shared storage; CPU-bound embedding and unkillable PDF parsing must leave the API process | M2.5 seam / P1 |
| D29 | Global CSRF + Origin middleware for unsafe methods (replaces per-route opt-in); Redis rate limits and per-workspace quotas | Cookie sessions make CSRF real (`POST /datasets` was unguarded); LLM spend and ingestion must be bounded per tenant | M2.5 |
| D30 | Pre-tenancy rows are backfilled by migration `0004` into a fixed, **member-less** legacy workspace (`00000000-0000-4000-8000-00000000a11c`) and `NOT NULL` is enforced in the same migration; an operator grants access with `app.cli grant-legacy` | Replaces the planned "0003 → manual backfill → 0004 refuses on nulls" sequence: `alembic upgrade head` never fails half-way, no data is invisible-but-ownerless by accident, and legacy data is exposed to nobody until explicitly authorised | M2.5 |
| D31 | Frontend route protection is a client-side `AuthGate` over `GET /auth/me`; no Next.js proxy/middleware | The session cookie is host-only on the API origin (`__Host-`), so the web server cannot read it; the gate is UX only, every request is authorised by the API | M2.5 |
| D32 | Session lookups hit PostgreSQL on each request (no Redis cache yet); `last_seen_at` is written at most every 5 minutes | One indexed lookup per request is cheap at current scale; a cache adds an invalidation path. Revisit with measured load. Re-reviewed in M2.5C: still no cache — revocation must be immediate and PostgreSQL stays authoritative | M2.5 |
| D33 | Quotas are **measured** from authoritative rows (no counters) and admitted under `SELECT … FOR UPDATE` on the workspace row, held until the new row commits | Deletes, failures and re-indexing can never desynchronise usage; concurrent requests serialise per workspace only. Verified on PostgreSQL: 12 concurrent uploads against a limit of 3 admit exactly 3 (12 without the lock) | M2.5C |
| D34 | AI metering via a `MeteredLLM` decorator over `LLMProvider` and `llm_usage_events`: a `pending` reservation (holds `LLM_MAX_TOKENS` against the monthly quota and a concurrency slot) is committed before the provider call and completed with provider-reported tokens or `unavailable`; stale reservations expire after the longest possible call | Reusable by M3 (any operation name); quota decisions are atomic; usage is never invented. Cost is not computed (no trustworthy price source) | M2.5C |
| D35 | Rate-limit outage policy: auth, uploads, AI, re-index and all state-changing requests fail closed (503); authenticated reads degrade open with a warning log | Never silently unlimited for anything expensive or mutating; a Redis blip does not take browsing down | M2.5C |
| D36 | `ObjectStorage` Protocol with `LocalObjectStorage` and `S3ObjectStorage` (boto3, private bucket, SSE, prefix); uploads spool to a bounded temp file, then `put_file`; readers use `open_local`; dataset service takes an async byte iterator (no FastAPI types) | One seam for documents and datasets; S3/R2/MinIO via configuration; memory-bounded. Orphan sweep runs only for local storage — shared buckets need a lifecycle rule | M2.5C |
| D38 | M3 planner is a LangGraph `StateGraph` (analyze → inspect dataset → retrieve policies → generate → validate → bounded correction → finalize); only `generate_plan` calls the LLM; graph state is a bounded `TypedDict` and its trace is stored with every version | Planning has real state, branching and retries; everything that can be deterministic is (schema, provenance, citations, validation) | M3 |
| D39 | The model returns a `PlanDraft` (steps, destination, cited source ids, assumptions); the server assembles the `PipelineSpec` (metadata provenance, source, schema snapshot, execution limits, policy excerpts) | The model cannot forge dataset ids, schemas or citation text; citations can only point at chunks actually retrieved for this workspace | M3 |
| D40 | Structured output via the optional `ChatRequest.response_format` (`json_schema` by default, configurable to `json_object`/`none`); output is always re-validated with Pydantic | Backward compatible with the existing provider; schema-constrained where supported, never trusted | M3 |
| D41 | Versions are immutable rows; revisions use optimistic concurrency (`base_version`) re-checked under the pipeline row lock after inference; no transaction is held during inference | Long LLM calls must not hold locks; concurrent revisions cannot both land; the loser's usage is still metered | M3 |
| D42 | Three deployment modes from one codebase: (1) cloud SaaS with approved uploads, (2) privacy-first planning from schemas/sanitized metadata without raw uploads, (3) fully self-hosted enterprise deployment (private storage, retrieval, inference, execution; M9). Provider, storage, vector and execution stay behind Protocols selected by `Settings`; no mode-specific forks | Private enterprise deployment is the product goal alongside SaaS; the editions must not diverge. Mode differences are configuration and policy, not code paths | M3 (objective), M9 |
| D43 | Planning sources are a registered dataset **or** a `schema_only` source (manual schema or `datapilot.schema.v1` metadata file, aggregates only). Schema-only specs carry no dataset id or location; `bound_dataset_id()` refuses them; `pipelines`/`pipeline_versions` have `CHECK (source_kind = 'dataset' OR dataset_id IS NULL)` (migration `0007`) | Raw records are never required for planning; a schema-only plan cannot reach preview or execution paths by accident: the type system, the spec helper and the database all refuse it | M3 |
| D44 | No sample values or records in LLM context for any source. The exact dataset block and a field-level disclosure are returned by `POST /pipelines/context-preview` and stored per version (`planning.llm_context`) | Disclosure must be precise and auditable, especially when the provider is a third party; aggregates are enough to plan | M3 |
| D45 | Policies can be supplied as sanitized policy notes (`P#` citations, `origin: "provided"`) as well as indexed documents (`S#`) | Privacy-first users can ground plans without uploading documents; notes stay untrusted, fenced, capped and are never confused with retrieved evidence | M3 |
| D46 | Revisions record `revision_changed_step`/`revision_removed_step` warnings against the previous valid spec | Live testing showed a small model silently weakening a policy-required bound during revision; the deterministic validator cannot judge semantics, so the human reviewer must see every change | M3 |
| D47 | Policy-backed constraints of the baseline version (latest valid, unflagged) are sent as `<mandatory_constraints>` and compared deterministically after generation; a weakening gets one correction, then the version is kept with `requires_review` (migration `0008`) | A structurally valid revision must never silently weaken a cited requirement, yet users may legitimately ask to relax one; review (not rejection) keeps intent while M6 approval stays blocked. Compliance itself remains M5 | M3 gate |
| D48 | Typed planning text with credential patterns is rejected (422); retrieved excerpts and previous plans are redacted; preview and planning share `gather_policy_sources` + `build_messages` and record `prompt_sha256` plus a per-call block manifest; `GET /pipelines/planning-provider` discloses provider, model and endpoint scope before inference | Disclosure must be exact and auditable for third-party providers; schema-only mode limits but does not guarantee confidentiality (names, statistics and policy text are still sent) | M3 gate |
| D50 | Clarification-first planning: deterministic, schema-aware detection of materially ambiguous requirements (column subsets without named columns, "clean" without an operation, "bad values" without a rule, column-like names absent from the schema) returns structured questions with suggested answers and free text, with **no inference**; answers are resolved by code into steps (column selection last, hygiene first) and the model only fills in what the user wrote in free text | The original failure ("clean the data, I want relevant columns only") came from the model guessing which columns were relevant; deciding that is the user's job, and answering it deterministically removes most inference. When answers fully determine the plan and no policy applies, no model call is made | M3.1 |
| D51 | Native Ollama provider (`LLM_PROVIDER=ollama`, `/api/chat`) with `format` = grammar schema (PlanDraft structure without length/pattern/count limits), `think`, `num_ctx`; one bounded retry when the runner crashes (HTTP 500 or an unfinished `done:false` body) | The OpenAI-compatible endpoint cannot disable thinking (qwen3.5 then spends output budget on reasoning) or set the context window; full-limit grammars are much larger and coincided with runner crashes; limits are still enforced by Pydantic | M3.1 |
| D52 | Thinking off by default for planning (`PIPELINE_LLM_THINK=false`) | Measured on the 16-case suite with qwen3.5:4b: off 16/16 passed, median 3.2 s, 27.4 k tokens; on 14/16, median 11.5 s, 33.5 k tokens | M3.1 |
| D53 | Inference reliability: pre-flight context budget (prompt + output must fit `LLM_CONTEXT_TOKENS`, policy excerpts shrink first, else 422 `context_too_large`); truncated (`finish_reason=length`) or context-filling replies are never parsed; corrections carry only the latest output plus grouped feedback (one line per root cause); identical consecutive outputs stop planning (`repeated_identical_output`); a model `select_columns` placed before steps that use dropped columns is moved last; model steps already covered by answered steps are dropped | The failed run grew 1.3 k → 3.8 k → 5.8 k prompt tokens, repeated one root cause 15 times per correction and repeated identical output; all of this was avoidable without weakening any validator | M3.1 |
| D54 | `unsupported` is a distinct version status (model returns `unsupported_reasons`; migration `0009`) | "Cannot be done with the allowlist" (joins, aggregation) is neither a clarification nor an invalid plan; users need the reason, not a failure | M3.1 |
| D49 | M4 reads plans only through `services.pipelines.spec_for_compilation`: workspace-scoped, `valid` only, re-parsed and re-hashed against `spec_hash`, no data access, no LLM; `requires_review` is passed through for M6 | One authorised, immutable hand-off; the compiler reuses `PipelineSpec` and needs no new validation infrastructure | M3 gate / M4 |
| D55 | M4 compiler is pure and deterministic (no DB, network, clock, LLM or records); it re-runs the M3 validator and schema flow on the spec before generating, and emits only literals plus calls into a bundled runtime (pandas, PySpark) or fixed quoted SQL templates | Byte-identical reproducible packages; the same validation boundary for LLM, clarification-built and reordered plans; no injection surface | M4 |
| D56 | Explicit target capability matrix; unrepresentable semantics (mean/median fills on non-float, float→decimal, float/decimal/timestamp→string casts, PySpark postgres writes) are rejected with `422 compile_unsupported`, never approximated | Exact cross-target semantics are verifiable; approximate code would silently change results | M4 |
| D57 | Artifacts: one row per (version, target, compiler version) + a zip in `ObjectStorage` under `ws/<ws>/artifacts/...`, sha256-checked on read, count/size bounded, deletable; any change to generated bytes bumps `COMPILER_VERSION` (now 1.1.0) | Idempotent compile, tenant-scoped storage, bounded growth, no stale package served for new compiler output | M4 |
| D58 | Review-required versions compile for inspection only: package download refused (`409 review_required`), manifest `runnable_release: blocked`, `approved: false` always, and the generated code itself refuses to run (no override) | A policy-weakened plan is never represented as execution-ready, even if its code is copied out of the preview | M4 |
| D59 | Portable bindings: input/output/rejected via CLI flags or `DATAPILOT_*` env, postgres credentials via `DATAPILOT_CONNECTION_<ID>`, SQL input from psql stdin; no paths, credentials or DataPilot URLs in packages; schema-only packages declare `binding_required` | Packages run on private infrastructure (D42) without DataPilot connectivity; schema-only plans stay unbound inside DataPilot | M4 |
| D60 | M4.1 data intelligence is deterministic and model-free: bounded record-level analysis of authorised datasets (sampling, candidate pruning, check/time budgets, explicit incomplete state) and metadata-only observations for schema-only sources; evidence graded `record_verified`/`statistical`/`metadata`/`name_heuristic` | Evidence that can be checked and reproduced; no new mandatory inference; schema-only never implies inspected records | M4.1 |
| D61 | Composite/redundancy claims require exact reconstruction from the parts on analysed rows; correlation and outlier fences only produce advisories | Coincidental cardinality or association never justifies deletion | M4.1 |
| D62 | Recommendations become M3.1 clarification questions (`source: intelligence`) with server-stored effects; consequential ones are never preselected, unanswered ones never applied, unsupported ones disclosed, not approximated | One clarification mechanism; explicit authorisation for inferred consequential changes | M4.1 |
| D63 | Confirmed decisions (answers, explicit drop/keep instructions, carried rejections) are enforced deterministically and verified by a coverage check; violations are errors; nothing accepted → `nothing_accepted` without inference | Fixes the observed "acknowledged but omitted" failure without NL intent verification (M5) | M4.1 |
| D66 | M5 validation is deterministic (no LLM extraction yet): narrow pattern extraction with `unparsed` → not verifiable → review, an independent oracle for synthetic tests, PostgreSQL synthetic runs only against an isolated database, reports bound to spec/validator/compiler/policy-context hashes | A model may not certify its own plan; false approvals are worse than reviews; the system-of-record database is never an execution target | M5 |
| D66 | Model-proposed conversions, fills and row removals are applied only when a requirement, instruction, answer, policy text, accepted decision or baseline step supports them (`app/pipelines/authorization.py`); others are withheld with a warning. M5 1.1 adds value/record preservation checks and never certifies a preservation rule whose scope was inferred from names | A broad instruction ("improve data types where appropriate") is not authorization; deterministic code, not prompts, decides what the model may change | M5 |
| D65 | Spec 1.1 separates row-level validation (step `on_failure`/`on_error`) from a pipeline-level failure policy (`reject_and_continue` default, `reject_and_warn`, `reject_and_fail_above_threshold`, `strict`) evaluated after all steps with integer basis-point arithmetic shared by API, UI and runtimes; 1.0 keeps the legacy `max_rejected_ratio` model, bytes and hash; precedence: operation `fail_pipeline` > pipeline policy; a policy-backed policy (reference to `quality`) is a floor. Compiler 1.2.0 | The fixed 5 % ratio failed legitimate cleaning runs and conflated "is this row valid" with "should this run fail"; historical versions must not change meaning | M4.1 refinement |
| D64 | Analysis cache on the workspace-scoped dataset row (`datasets.intelligence`, migration 0011) keyed by analysis version, budget, checksum and schema fingerprint; only decisions (column names + actions) reach the model | No stale or cross-tenant reports; no record values or evidence in prompts | M4.1 |
| D67 | Managed execution: the API never runs pipeline code or talks to Docker. A separate RQ worker runs the deterministic compiler output in a fresh, locked-down container (`--network none`, read-only rootfs, cap-drop ALL, no-new-privileges, uid 10001, resource limits, no socket or secrets). Files cross the boundary only as tar streams on stdin and stdout. A missing sandbox fails closed; there is no host fallback, and `process` mode is refused in production | The API stays unprivileged. Isolation does not depend on what the code does. Executing on the API host would be a single point of compromise | M6 |
| D68 | Approval binds the version, spec hash, artifact and package hash, target, compiler and validator versions, report id and digest, policy context, dataset and checksum, binding, limits, failure policy and approver. It is reusable until its TTL or revocation and invalid on any drift. It is re-checked at submission and deeply by the worker (package re-hash and structure, deterministic recompile, input re-hash) | What a person approved is exactly what runs. A stale report, a recompile or a dataset change cannot inherit an approval | M6 |
| D69 | Durable dispatch: commit the row, then enqueue the id only. A maintenance loop dispatches deferred rows and recovers stale ones. Claiming is a conditional `queued→preparing` update, terminal states are final, and retries are bounded | Redis outages and duplicate deliveries cannot lose or double-run work. No record values ever enter the queue | M6 |
| D70 | Review resolutions apply only to an allowlist (`preservation_scope_inferred`, `untraced_value_change`, `untraced_destructive_step`). They are matched by fingerprint, recorded with a note and user, never edit the plan, and are part of the policy-context hash | A person can confirm an inference without a blanket bypass. Blocking, `requires_review` and unparsable findings still need a revision | M6 |
| D71 | Recommendation decision summaries ("Accepted: …", "Rejected: …") are never read back as requirement or authorization text. Decisions are enforced only through directives and protected steps (validator 1.2.1) | Re-reading "Rejected: Enforce Discount between 0 and 1" demanded the rejected rule. "Remove Region_and_Sales_Rep" authorized row rejection on Region and Sales_Rep | M6 |
| D72 | Schedules bind one approval (Mode A fixed snapshot) and submit every occurrence through `executions.create`; any approval problem blocks the schedule; re-authorization means attaching a fresh, matching approval and then explicitly resuming | Recurring runs must never turn a time-limited human approval into a standing permission, and worker-side verification stays the final gate | M7 |
| D73 | A separate scheduler process with a durable occurrence ledger (`UNIQUE (schedule_id, scheduled_for)`, `UNIQUE (occurrence_id)` on executions, `SKIP LOCKED`, claim lease, key `schedule-occurrence:<id>`) | At most one run per occurrence across crashes and concurrent schedulers, with no Docker access and no new infrastructure (no Airflow or Prefect) | M7 |
| D74 | Wall-clock schedules are computed on naive local time with croniter, then converted with zoneinfo: nonexistent times shift forward, ambiguous times run once, duplicates are removed | Predictable DST behaviour that users can preview | M7 |
| D75 | Operational numbers come only from persisted measurements; unmeasured values are null ("—"); a median needs 3 samples and a P95 needs 20; memory and CPU are reported as not measured | No fabricated metrics (CLAUDE.md UI principles) | M7 |
| D76 | Alerts are in-app, deduplicated by a partial unique index on unresolved fingerprints and resolved automatically when the condition clears; monitoring rules never change run status | Alert fatigue control without third-party dependencies; the failure policy remains the only thing that stops a run | M7 |
| D77 | Infrastructure retries re-queue the same run with exponential backoff and jitter (`next_attempt_at`); user retries are new runs (`retry_of_execution_id`) offered only for transient failure codes after a full approval re-check | Never confuse a retry with a new authorization, and never retry a deterministic failure | M7 |
| D78 | Lineage is built from approval bindings, runs, outputs and `source_execution_id`, bounded (150 nodes, depth 8, fan-out), with planned edges marked; column lineage is derived from allowlisted ops and never inferred from names | Real provenance only; bounded queries keep it tenant-safe and cheap | M7 |
| D79 | A text column with 50% or more valid ISO dates is a partial date candidate, with exact valid, invalid, other-format and ambiguous counts; the column name is supporting evidence only (analysis 1.1.0) | A date column with a minority of invalid values must be surfaced for an explicit user decision, never cast or cleaned silently | M7 refinement |
| D80 | Validator 1.4.0: invalid-value rejection is checked on the cast's own `on_error` (never the run-level failure policy); prohibited and "no additional" operations must be absent or backed by another rule; explicit output names are checked | Recognising wording is not verification; the plan's actual operations and parameters decide | M7 refinement |
| D81 | New plans drop `select_columns` steps that keep exactly the current columns in order; stored versions are never rewritten | Removing a provable no-op is safe; anything whose equivalence cannot be shown stays | M7 refinement |
| D82 | M7.5 (premium frontend and professional UX) is inserted before M8; M8 becomes production deployment and security hardening, M9 private enterprise deployment. M7.5 is frontend-only and keeps every backend contract and security boundary | The product needs a professional user experience before public launch; doing it before deployment hardening avoids reworking deployed UI, and keeping it frontend-only protects the verified M0-M7 behaviour. The three deployment modes (D42) are unchanged | 2026-12-06 |
| D83 | The web build falls back to the local API only outside production. A production build without `NEXT_PUBLIC_API_BASE_URL`, or a hosted page configured with a loopback API, fails every call with `api_unavailable` before any request (`lib/api/client.ts::apiUrl`) | A hosted frontend (Vercel) must never call a visitor's localhost; a missing backend is shown honestly, not as a broken page | M7.5 |
| D84 | Hosted web reaches the API through a same-origin Next.js proxy (`src/proxy.ts`, `/api/v1/*` → `API_PROXY_TARGET`). The proxy authenticates with `PROXY_SHARED_SECRET` and forwards the client IP, which the API trusts only with that secret | Keeps the `__Host-` HttpOnly `SameSite=Lax` cookie first-party without a purchased domain, `SameSite=None` or a CORS wildcard. CSRF/Origin checks are unchanged | M8 |
| D85 | With an external LLM (`LLM_EXTERNAL=true`), workspaces are retrieval-only until an owner/admin opts in (`workspaces.external_ai_consent_at`). The server enforces this for answers and for policy content in planning; revoking is immediate; embeddings stay in-process (ONNX) | The user explicitly asked for opt-in, revocable, server-side consent. Never silently fall back to external inference | M8 |
| D86 | Free hosting runs only the API process. Managed execution and scheduling are refused server-side (`EXECUTION_SANDBOX=disabled`, `SCHEDULING_ENABLED=false`), never emulated in the API. Vectors live in PostgreSQL (pgvector, exact per-workspace scan) and files in a private S3-compatible bucket (B2) | No Docker or worker on free plans. Generated code must never run in the API process. Render disks are ephemeral | M8 |
| D87 | Hosted LLM is Google Gemini's free tier (`LLM_PROVIDER=gemini`, `gemini-3.5-flash-lite`) instead of Groq, with `LLM_DOCUMENT_CONTENT_ALLOWED=false`: answers are always retrieval-only, consent cannot be turned on, policy documents/notes are refused in planning. `GeminiProvider` maps thinking off to `reasoning_effort: minimal` and rewrites `patternProperties` to `additionalProperties` in the decoding grammar only | Groq authentication failed repeatedly. Free-tier prompts may be used by Google, so no document content or private data is sent. Measured on the planner eval: tuned 14/16, holdout 6/8, every miss a 503 or a clarifying question; structural validity 1.0, 0 false approvals | M8 |
| D37 | Client IP for limits: `X-Forwarded-For` honoured only when the socket peer is in `TRUSTED_PROXIES`, taking the right-most untrusted hop; uvicorn `--proxy-headers` is not used | Spoofed headers from clients cannot choose a rate-limit identity | M2.5C |

## 3. Frontend ↔ backend communication

- Base URL: `NEXT_PUBLIC_API_BASE_URL` (public, build-time inlined; required for production
  builds, no localhost fallback, see D83). URLs are built with `apiUrl`. All calls via
  `src/lib/api/client.ts::apiRequest`, which applies a timeout, parses the error envelope,
  and throws a typed `ApiError` (`code`, `status`, `requestId`, `details`).
- API versioning by path prefix: `/api/v1`. Every response carries `X-Request-ID`
  (exposed via CORS) — show it in error UIs for support.
- CORS: explicit origins from `CORS_ORIGINS`, credentials allowed (session cookie). The client
  sends `credentials: "include"`, `X-DataPilot-Client: web` on unsafe methods and
  `X-Workspace-Id` for the selected workspace (`src/lib/api/session.ts`). A `401
  unauthenticated` response ends the client session and redirects to `/login?next=…`.
- Auth (M2.5): `AuthProvider` loads `GET /auth/me`; `AuthGate` renders `/login` and `/register`
  without the shell and redirects every other route when there is no session. Authorization is
  enforced only by the API (`get_current_session` → `get_workspace` → services taking
  `WorkspaceContext`); see [saas-architecture.md](saas-architecture.md).
- **[Planned]** Long-running AI work (planning, generation) runs as async jobs with status
  polling or Server-Sent Events; RAG answers stream via SSE.

```mermaid
sequenceDiagram
    participant B as Browser (Next.js)
    participant A as FastAPI
    participant P as PostgreSQL
    participant R as Redis
    B->>A: GET /api/v1/health/ready (Origin: localhost:3000)
    par concurrent, timeout each
        A->>P: SELECT 1
        A->>R: PING
    end
    A-->>B: 200 {status: ready} / 503 {status: not_ready} + X-Request-ID
```

## 4. AI workflow [M2 RAG, M3 planning, M4 compilation, M4.1 data intelligence, M5 validation and M6 execution implemented]

M4.1 inserts a deterministic intelligence step before planning (analysis → objective-aware
recommendations → decision questions → enforced and verified decisions); see
[intelligence.md](intelligence.md).

Principles:
- Use LangGraph only where a workflow genuinely has multiple steps with state, branching,
  or retries (pipeline planning + validation-correction loop). Plain functions elsewhere.
- One `LLMProvider` interface (`complete(ChatRequest)`); structured output is requested with
  the optional `ChatRequest.response_format`. Every workspace call goes through `MeteredLLM`
  (quota + `llm_usage_events`), never logged with prompts or secrets.
- Structured output is validated against Pydantic models; invalid output triggers a bounded
  number of repair attempts, then a surfaced failure (never silent acceptance).
- Untrusted content (documents, schema metadata, policy notes, user text) is passed as delimited
  data and never concatenated into system instructions. Planning prompts never contain records
  or sample values (D44).

```mermaid
flowchart TD
    req[NL requirement] --> understand[Requirement understanding]
    understand --> ctx[Gather context:<br/>dataset schema profile + retrieved standards]
    ctx --> plan[Plan steps]
    plan --> spec[Generate PipelineSpec JSON]
    spec --> validate{Pydantic + semantic validation}
    validate -- errors, attempts < N --> repair[Feed errors back to LLM] --> spec
    validate -- errors, attempts = N --> fail[Return validation report to user]
    validate -- valid --> compile[Deterministic compiler → SQL / Python / YAML]
    compile --> review[Human review & approval]
```

**Implemented in M3** (`app/pipelines/planner.py`, D38-D41): `analyze_requirement` (deterministic;
too-short requirements ask for clarification without a model call) → `inspect_dataset` →
`retrieve_policies` (the existing `KnowledgeRetriever`, workspace-scoped, optional document
filter, `PIPELINE_POLICY_TOP_K`, context capped at `PIPELINE_POLICY_MAX_CHARS`) →
`generate_plan` (metered model call, `PIPELINE_LLM_MAX_TOKENS`) → `validate_plan` (Pydantic +
schema-flow validation) → `prepare_correction` (findings fed back) → … → `finalize`. At most
`PIPELINE_MAX_INFERENCE_ATTEMPTS` (default 3) model calls per plan. Requirement, dataset
profile and policy excerpts are delimited data blocks that cannot close their own tags.

## 5. RAG architecture [Implemented M2]

Summary; full design in [rag-architecture.md](rag-architecture.md) and setup in
[knowledge-assistant.md](knowledge-assistant.md).

1. **Ingest**: upload (header guard, streamed size limit, type check, SHA-256 duplicate check) →
   file stored under `STORAGE_DIR` → background extraction (PDF with page numbers, Markdown with
   heading paths, text) → token-aware chunking → chunks saved in PostgreSQL.
2. **Embed and index**: Sentence Transformers (default `all-MiniLM-L6-v2`) → persistent
   ChromaDB collection with deterministic chunk ids.
3. **Retrieve**: query embedding → top-k cosine search (optional document filter) → drop chunks
   below `RAG_MIN_SIMILARITY`. Nothing left means `insufficient_context` without calling the LLM.
4. **Generate**: prompt with delimited, numbered sources treated as data; the model answers only
   from them and marks claims with `[Sn]`.
5. **Cite**: markers are resolved to document, page or section and excerpt from server metadata;
   unknown markers are removed; no valid citation means `insufficient_context`.
6. **Evaluate**: fixed synthetic question set with expected sources, hit@k and MRR, threshold
   sweep. See [rag-evaluation.md](rag-evaluation.md).

## 6. Pipeline generation lifecycle

```mermaid
stateDiagram-v2
    [*] --> Draft: requirement submitted
    Draft --> Planned: plan + spec generated
    Planned --> Invalid: validation failed
    Invalid --> Planned: user edits / regenerate
    Planned --> Validated: all validation checks pass
    Validated --> Approved: human approves spec version
    Approved --> Queued: execution requested
    Queued --> Running: worker picks up job
    Running --> Succeeded
    Running --> Failed
    Validated --> Planned: spec edited (new version)
    Approved --> Planned: spec edited (approval void)
```

Every edit creates a new immutable spec version. Approval binds to a specific version hash.

## 7. Validation architecture [Implemented M5]

Details: [validation.md](validation.md). `POST /pipelines/{id}/versions/{v}/validation` runs, in
a bounded worker thread and without any model call: structural re-validation and hash check;
requirement coverage (deterministic constraint extraction from the requirement, revision
instructions and clarification decisions, compared with the spec); M4.1 decision coverage;
policy compliance (cited excerpts, policy notes, baseline policy-backed constraints; modality
aware; conflicts surfaced, never auto-resolved); semantic analysis (proven errors vs risks,
untraced destructive steps); synthetic testing (generated fixtures, independent oracle, pandas
subprocess, PostgreSQL in throwaway schemas only with an isolated `VALIDATION_SQL_URL`, YAML
round trip, PySpark compile-only); target compatibility; impact assessment; and the readiness
gate (`ready_for_approval | review_required | validation_failed | insufficient_evidence |
unsupported`). Reports are immutable rows bound to spec hash, validator version, compiler
version and policy-context digest; stale reports never count as ready.

## 8. Execution worker architecture [Implemented M6]

See [execution.md](execution.md) for the full request flow, isolation, state machine and
verification. In summary:
1. The API records an approval and an execution row, then enqueues only the execution id.
2. The RQ worker claims the row and re-verifies the approval, package, compiled code and input.
3. The worker streams the generated pandas package and the input CSV into a fresh runner
   container: no network, read-only, non-root, resource-limited, no socket or secrets.
4. The worker verifies the output contract.
5. The worker publishes outputs to workspace object storage and records measured metrics and
   lifecycle events.

Managed execution covers pandas only. Database destinations, when added, will need an explicitly
approved network destination.

## 9. Database responsibilities

| Store | Owns |
|-------|------|
| PostgreSQL | users, workspaces, memberships, sessions, usage events; projects, datasets + versions + profiles, documents (metadata), pipeline specs + versions, approvals, executions, logs index, metrics |
| ChromaDB (dev) / pgvector (prod, D27) | chunk embeddings + `workspace_id`/document metadata (rebuildable from PostgreSQL chunks) |
| File/object storage | original uploads, extracted text, pipeline outputs (local disk in dev, S3 later) |
| Redis | job queue, short-lived job state; nothing authoritative |

Migrations: Alembic (from M1). Schema changes only through migrations.

## 10. Future scaling considerations

- API is stateless → horizontal scaling behind a load balancer; worker pool scales independently by queue depth.
- Move file storage to S3, Postgres to RDS, Redis to ElastiCache/Valkey, ChromaDB to a managed or server-mode deployment.
- Sandbox: Docker on worker hosts initially; consider ECS tasks / Firecracker for stronger isolation.
- PySpark execution target for large datasets via the same compiler (new backend, same spec).
- Rate limiting and per-tenant quotas for LLM calls; response caching for retrieval.
- Authentication/authorization: first-party sessions + workspace RBAC in M2.5 (D24, D25); OIDC/SSO and MFA later. See [saas-architecture.md](saas-architecture.md).
