# DataPilot AI — Implementation Roadmap

Status values: **Done**, **In progress**, **Not started**. Update this file in the same
change that moves a milestone.

| Milestone | Status | Depends on |
|-----------|--------|------------|
| M0 Foundation and architecture | **Done** | — |
| M1 Dataset management | **Done** (unit, UI and live PostgreSQL verified) | M0 |
| M2 Enterprise Knowledge Assistant | **Implemented** — live LLM citations and PostgreSQL verified | M0 (M1 storage patterns) |
| M2.5 SaaS Foundation (auth, workspaces, isolation, quotas) | **Done** — A/B (auth, workspaces, isolation) and C (rate limits, quotas, AI metering, object storage) implemented and verified. P1 items remain before public launch | M2 |
| M3 Autonomous pipeline planning | **Done** — planner, spec, validation, versions, UI; amended with schema-only sources, policy notes and context disclosure (privacy-first planning); release-readiness gate passed (revision integrity, privacy, exact disclosure, M4 hand-off, real-browser walkthrough); M3.1 clarification-first planning and inference reliability (16/16 eval with qwen3.5:4b) | M1, M2, **M2.5** |
| M4 Code generation | **Done** — deterministic compiler 1.1.0 (pandas and PostgreSQL execution-tested, PySpark compile-only, YAML round-trip), artifacts/packages API with review restrictions, code workspace UI | M3 |
| M5 Pipeline validation | **Done** — deterministic validation, policy compliance, synthetic tests, readiness gate; refinement (validator 1.1.0): value/record preservation, authorization of model steps, recommendations for mixed requirements (`docs/validation.md` §8) | M3, M4 |
| M6 Pipeline execution | **Done** (v0.6.0): approvals, runtime binding, RQ worker, Docker sandbox, Execution Workspace; validator 1.3.0, compiler 1.2.1; manual browser walkthrough passed for spec 1.1 and spec 1.0 pipelines | M5 |
| M7 Monitoring and observability | **Done** (v0.7.0): scheduling, monitoring, alerts, lineage, quality, analytics; refinement with intelligence 1.1.0, validator 1.4.0, compiler 1.2.1 | M6 |
| M7.5 Premium frontend and professional user experience | **Released as v0.7.5** (2026-12-07; the approved second design pass with the Pipeline Studio layout refinement, see §M7.5): design tokens and motion, collapsible grouped shell with command palette and theme switcher, real-data dashboard, Pipeline Studio (stages, workflow canvas, inspector, guided plan form, rejected-record inspector), dataset explorer, intelligence evidence cards, lineage focus, alert grouping, auth layout | M7 |
| M8 Production deployment and security hardening | Not started | M1–M7.5 |
| M9 Private enterprise deployment | Not started | M8 |

**Product objective (2026-11-28).** Private enterprise deployment alongside the public SaaS
edition, from one codebase with three modes: cloud SaaS, privacy-first planning (no raw data
uploads) and fully self-hosted (see architecture D42, saas-architecture §15). Every milestone from
M4 onward must preserve: portable code generation (no cloud-only services in specs or compiled
code), local/private execution, deployment-agnostic provider/storage/vector/execution interfaces,
and schema-only plans that can be bound to private data later.

## M0 — Foundation and architecture

Delivered:
- Repository structure (`apps/api`, `apps/web`, `docs`, `infrastructure`, `scripts`).
- Docs: `CLAUDE.md`, architecture, pipeline spec (design), API spec, this roadmap.
- API: app factory, typed settings (`.env`), JSON/console logging with request IDs, error
  envelope, last-resort 500 handling, CORS allowlist, `GET /api/v1/health/live`,
  `GET /api/v1/health/ready` (Postgres + Redis, concurrent, timeouts, 503).
- API tests: 24 unit tests (health, errors, request IDs, config, CORS) + 1 opt-in
  integration test.
- Web: Next.js 16 shell, sidebar/mobile navigation, live System status card, honest empty
  states for Datasets, Knowledge Assistant, Pipeline Builder, Monitoring.
- Infra: Docker Compose (Postgres 17, Redis 7.4) with health checks, volumes, localhost-only
  ports, required passwords; `.env.example`; `scripts/verify.ps1`.

Acceptance criteria:
- [x] Backend lint (ruff), types (mypy strict), unit tests pass.
- [x] API starts with uvicorn; live = 200; ready = 503 when dependencies are down.
- [x] Frontend typecheck, lint, production build pass; UI checked at desktop and mobile width.
- [x] `docker compose config` validates.
- [x] Containers started and healthy; ready = 200; integration test passes (2026-11-26).

Deferred deliberately: Alembic and ORM base (M1, with the first table); frontend unit test
runner (M1, with the first interactive feature); API/web Dockerfiles (M8); auth (before
multi-user use).

## M1 — Dataset management

Delivered across M1A, M1B, and M1C:
- **Database foundation (M1A):** Declarative Base with PostgreSQL naming conventions (`app.db.base.Base`),
  `Dataset` ORM model, async session factory, request-scoped `get_db_session` dependency,
  and async Alembic migration environment (`0001_create_datasets_table`).
- **Ingestion & Profiling API (M1B):** Multipart CSV upload with streaming to managed local storage,
  hash computation (SHA-256), size validation (50MB limit), non-CSV rejection, asynchronous Pandas
  threadpool profiling, inferred column types, data quality metrics (null %, distinct counts,
  duplicate rows), and preview generation. Endpoints: `POST /api/v1/datasets`, `GET /api/v1/datasets`,
  `GET /api/v1/datasets/{id}`, `GET /api/v1/datasets/{id}/schema`, `GET /api/v1/datasets/{id}/quality`,
  `GET /api/v1/datasets/{id}/preview`.
- **Frontend Management UI (M1C):** Enterprise Next.js App Router dataset management interface:
  drag-and-drop CSV upload with size and type validation, dataset metrics overview, dataset listing table
  with search filter, detailed view with tabbed Sample Preview (horizontally scrollable, styled nulls),
  Inferred Schema breakdown table with typed badges, and Data Quality distribution view.

Acceptance criteria:
- [x] Upload rejects non-CSV / oversized / malformed files with clear errors.
- [x] Schema profile stored and returned by API.
- [x] Preview paginated and bounded to 100 rows maximum.
- [x] UI list and detail pages backed by real API data; no mock or fake metrics.
- [x] Strict TypeScript, lint, and production builds pass.

Acceptance: upload rejects non-CSV / oversized / malformed files with clear errors; profile
stored and returned; preview paginated; tests for parsing edge cases (encodings,
delimiters, empty files, header-only); UI list + detail pages backed by real API data.

## M2 — Enterprise Knowledge Assistant

Status: implemented; live LLM citations and PostgreSQL verified. Details:
[knowledge-assistant.md](knowledge-assistant.md), [rag-architecture.md](rag-architecture.md),
[rag-evaluation.md](rag-evaluation.md), handoff notes in [m2-handoff.md](m2-handoff.md).

Delivered:
- Alembic migration `0002` (knowledge tables); head is 0002.
- Document upload, list, get, delete and re-index API (PDF, Markdown, text) with size limits,
  duplicate detection and a custom-header CSRF guard.
- Extraction (PDF pages, Markdown headings), token-aware chunking, Sentence Transformers
  embeddings, persistent ChromaDB, in-process ingestion runner with startup reconciliation.
- Retrieval with similarity floor (`RAG_MIN_SIMILARITY=0.40`), OpenAI-compatible LLM client,
  server-validated citations, `insufficient_context` handling, conversations and messages API,
  `GET /knowledge/status`.
- `/knowledge` UI: overview strip, documents panel, persisted conversations, citation sheet.
- Evaluation: synthetic corpus, regression test, and `apps/api/scripts/evaluate_rag.py`.
- Tests: 303 passed, 2 skipped (opt-in real-model and PostgreSQL integration); ruff, format and
  mypy clean; frontend 20 vitest tests.

Acceptance checklist:
- [x] Upload PDF and Markdown; indexed with page numbers (live run, SQLite).
- [x] Re-index does not duplicate vectors; duplicate upload returns 409; delete removes vectors.
- [x] Unrelated question returns `insufficient_context` without an LLM call.
- [x] Retrieval evaluation reported with real model (hit@k, MRR, threshold sweep).
- [x] Prompt-injection test documents do not change behaviour (deterministic tests).
- [x] Conversation persisted and reopened via `?conversation=` in the UI.
- [x] Answer with valid citations from a live LLM: `qwen2.5:3b` via Ollama answered with
      validated `[S1]` citations. `qwen2.5:1.5b` emits no markers and is withheld (see
      docs/rag-evaluation.md).
- [x] Citation sheet checked in the browser against a real cited answer: it shows document,
      section, similarity and excerpt. History reload checked on the production build.
- [ ] Browser checks of upload, delete and re-index *buttons* (these flows were verified through
      the API), and of tablet and mobile layouts.
- [x] `docker compose up -d`, `uv run alembic upgrade head` (head `0002`, `alembic check` clean) and
      `DATAPILOT_INTEGRATION=1 uv run pytest -m integration` (2 passed) against live PostgreSQL;
      CSV ingest, document indexing, cited RAG answer and conversation persistence verified over
      HTTP against PostgreSQL, Redis, ChromaDB and Ollama (2026-11-26).

Known follow-ups: PDF extraction cannot be force-killed (move to a subprocess or the M6 worker);
status card shows the embedding model as not loaded until documents change; response streaming
(SSE) and an evaluation endpoint were not implemented.

Pre-M3 audit: [audits/m0-m2-final-audit.md](audits/m0-m2-final-audit.md). Verdict:
**CONDITIONAL GO** for the single-user scope; superseded by the SaaS objective — M2.5 must land before M3. No open critical findings; browser checks of the document buttons and
tablet/mobile layouts are still open.

## M2.5 — SaaS Foundation

Reason: the product is now a public multi-tenant SaaS (architecture D23). Full design, risks and
acceptance criteria: [saas-architecture.md](saas-architecture.md) §11.

P0 (mandatory before M3, in order): production-aware settings · identity schema (`0003`,
`bootstrap-owner` backfill, `0004` enforce) · auth API (argon2id, hashed opaque sessions,
cookie) · global CSRF/Origin middleware + credentialed CORS · workspace authorization on every
route/service (404 cross-tenant) · tenant-scoped `VectorStore` + `reindex-all` · `ObjectStorage`
seam (dataset service off FastAPI types) · Redis rate limits, quotas, LLM usage metering ·
frontend login/register/session/workspace header · cross-tenant negative test matrix.

P1 (before public launch, may run alongside M3): email verification + password reset, RLS,
pgvector, S3 storage, ingestion in RQ worker with killable PDF subprocess, Dockerfiles/CI,
security headers, Sentry, backups + restore drill, account deletion/export, production deploy.

P2 (later): invites/member UI, OIDC/SSO, MFA, billing, audit log.

### M2.5A/B status (2026-11-27) — implemented and verified

Done: settings + production validator · identity schema (`0003`) and tenancy enforcement with
legacy backfill (`0004`, decision D30) · `grant-legacy` and `reindex-all` CLI · auth API
(register/login/logout/logout-all/me/profile/password; argon2id; hashed opaque sessions; generic
login errors; constant-work unknown-email path) · global CSRF/Origin middleware + credentialed
CORS · auth rate limits on Redis (fail closed) · workspace dependencies and RBAC on every
dataset, document, knowledge and conversation route/service (404 cross-tenant) · tenant-scoped
`VectorStore` (Chroma `workspace_id` metadata + filters) and PostgreSQL re-validation by
workspace · workspace-prefixed storage keys (`ws/{id}/…`); dataset storage now honours
`STORAGE_DIR` · frontend login/register/account pages, auth gate, user menu with workspace
switcher, credentialed client · cross-tenant negative matrix.

Verification: 385 API unit tests + 25 web tests; migration upgrade/downgrade/re-upgrade on a
restored copy of the dev database (row counts preserved, composite FKs and per-workspace unique
enforced, `alembic check` no drift); live two-user run against PostgreSQL, Redis, ChromaDB,
sentence-transformers and Ollama (37/37), legacy-grant run (15/15); browser login → upload →
ask → cite → sign-out flow.

Operator step on existing installs: `grant-legacy` then `reindex-all` (API stopped).

### M2.5C status (2026-11-27) — implemented and verified

Done: per-user Redis rate limits for all authenticated APIs, uploads, AI questions and
re-indexing (D35 outage policy) · trusted-proxy client IPs (D37) · workspace quotas for dataset
and document counts, stored bytes, per-file size, indexed chunks, AI requests/day, AI
tokens/month, concurrent AI calls and concurrent ingestion, admitted under a workspace row lock
(D33) · `llm_usage_events` (migration `0005`) and `MeteredLLM` metering with reported /
unavailable token sources (D34) · `ObjectStorage` with local and S3 backends shared by documents
and datasets; dataset service free of FastAPI types (D36) · production validator for S3,
placeholder secrets and https endpoints · `GET /workspace/usage` and the Account → Workspace
usage section · session caching reviewed and rejected (D32).

Verification: 435 API unit tests (quotas, metering, rate limits incl. expiry and Redis outage,
proxy parsing, settings, S3 adapter and a full API flow on moto S3); 4 PostgreSQL/Redis
integration tests (concurrent reservations; negative control without the lock over-admits
12/12); live run against PostgreSQL, Redis, ChromaDB and Ollama (15/15, Ollama-reported tokens
recorded exactly); 28 web tests; headless-browser regression (17/17).

Not verified: a real cloud bucket (no credentials available) — the S3 adapter is verified
against moto only.

Acceptance: see saas-architecture.md §11 (401 on non-public endpoints; cross-tenant matrix
passes; no cross-tenant dedupe 409; vector queries require `workspace_id`; CSRF on all unsafe
methods; secure session cookie; 429/quota responses; local data survives migration; production
config validator; full verification passes).

## M3 — Autonomous pipeline planning

Scope: `PipelineSpec` Pydantic models per `docs/pipeline-specification.md`, operation
registry, LangGraph planning workflow (requirement → context → plan → spec → validate →
bounded repair), spec versioning in Postgres, UI to submit requirements and review specs.

Acceptance: invalid LLM output never stored as valid; unknown ops rejected; spec versions
immutable with hashes.

### M3 status (2026-11-28) — implemented and verified

Done: strict `PipelineSpec` v1.0 models (discriminated union over 11 allowlisted operations,
`managed_dataset` and registered-`postgres` outputs, policy references, assumptions, warnings) ·
deterministic schema-flow validator · LangGraph planner with bounded correction, metered via
`MeteredLLM` (every attempt) · structured-output support on `ChatRequest` · migration `0006`
(`pipelines`, immutable `pipeline_versions`) · planning/revision/history APIs with writer-role,
CSRF, rate limits, quotas and optimistic concurrency · Pipeline Builder UI (dataset and schema,
policy documents, requirement, progress, workflow view, JSON, findings, citations,
clarifications, assumptions/warnings, revisions and history).

Verification: 503 API unit tests (47 spec/validator, 21 planner/API incl. malformed output,
bounded correction, injection, invented citations, quotas, provider failure, viewer/cross-tenant,
concurrent revision); 32 web tests; live end-to-end with `qwen2.5:3b` (valid on the first call
in 3/3 runs after the validator/prompt fix: 3.8-7.9 s, ~1,300 prompt + ~430 completion tokens;
one earlier run exhausted 3 attempts and was correctly stored as invalid); headless-browser E2E
11/11 (plan via UI needed 2 automatic corrections, 20 s; revision added the requested step).

Limitations: planning is synchronous (no job queue until M6); quality depends on the model —
a 3B local model sometimes needs corrections; no compiler/execution (M4-M6).

### M3 amendment (2026-11-28) — privacy-first planning, implemented and verified

Done: schema-only planning sources (manual schema or strictly validated `datapilot.schema.v1`
metadata file with aggregate statistics only) · `schema_only` spec source with
`bound_dataset_id()` guard · sanitized policy notes cited as `P#` (`origin: "provided"`) ·
sample values removed from LLM context for every source · `POST /pipelines/context-preview`
(validate + exact context + disclosure, no inference) and per-version `planning.llm_context` ·
migration `0007` (`source_kind`, `policy_notes`, `CHECK (source_kind = 'dataset' OR dataset_id
IS NULL)`) · revision regression warnings (`revision_changed_step` / `revision_removed_step`) ·
Pipeline Builder source modes (dataset / metadata file / manual schema), policy-note editor and
disclosure panel.

Verification: see the M3 completion report in this change (unit, web and live E2E results).
Live E2E with `qwen2.5:3b`: dataset + indexed policy (valid, 1 call, 1,212 + 415 tokens, 4.0 s),
schema-only + policy note (valid, 1 call, 1,143 + 351 tokens, 3.8 s), schema-only revision
(valid, 1 call, 1,729 + 409 tokens, 4.5 s; the model weakened the amount bound and the new
warnings flagged it). Migration `0007` upgrade/downgrade/upgrade on PostgreSQL 17; the check
constraint rejected a schema-only row pointing at a dataset.

### M3 release-readiness gate (2026-11-28)

Gaps found and fixed:
- **Revision integrity.** A structurally valid revision could silently weaken or drop a
  policy-backed step (seen live). Now: baseline = latest valid, unflagged version; its
  policy-backed steps are sent as `<mandatory_constraints>`; a deterministic strength comparison
  gives one correction, then keeps the plan with `requires_review` (migration `0008`). The flag
  persists until the constraint is restored. UI: "Review required" badge in the header and in
  version history. The "Valid plan" label became "Structurally valid", with an explicit note that
  policy compliance is not checked (M5).
- **Privacy.** Typed text containing credentials is rejected (`422 possible_credential`).
  Retrieved excerpts and previous-plan JSON are redacted before prompting or storing. The
  disclosure now lists revision and correction extras plus a confidentiality caveat. Per-call
  manifests record which data blocks each request carried; detection was fixed so the system
  prompt's quoted tag names do not count.
- **Exact preview.** Preview and planning share one gatherer and one prompt builder.
  `prompt_sha256` matched between preview and the recorded run, live and in the browser (2/2).
- **Provider disclosure before inference.** `GET /pipelines/planning-provider`; shown above
  *Generate*.
- **M4 hand-off.** `spec_for_compilation`: workspace-scoped, valid-only, re-hashed, no data, no
  LLM. Tampering is detected.
- **UI (found in the browser).** A rejected metadata file stayed selectable: it is no longer kept.
  At 390 px an `sr-only` header escaped the schema table's scroll container and caused page
  overflow: fixed. The validation card no longer says "checks passed" on a review-required
  version.

Verification: API 574 passed + 6 integration tests run live (6/6: real embedding model,
PostgreSQL quota concurrency, readiness against PostgreSQL + Redis); 38 web tests; typecheck,
lint and build pass; migration `0008` up/down/up on PostgreSQL. Live LLM gate (`qwen2.5:3b`):
- credential rejected before inference;
- document credential redacted in preview and storage;
- no sample values;
- preview hash equals the recorded hash;
- a revision asking to drop the amount rule was flagged `requires_review` after 1 correction:
  2 calls, 5,685 + 624 tokens, 6.1 s.

Real Chrome walkthrough (Claude in Chrome, against the dev servers):
- registration rate limit hit after scripted runs (expected; waited for it to reset);
- uploaded dataset + indexed document: preview → generate (valid, S1 citations, 7.6 s) →
  revision removing a policy rule (Review required, 2 calls);
- metadata file: invalid file rejected with field errors; valid file + policy note → valid
  schema-only plan with a P1 citation (3.7 s);
- manual schema: invalid column name rejected; then a valid plan (2.5 s);
- persistence and version history survive a reload;
- 390 px layout has no horizontal overflow; no console errors.

Remaining limitations:
- Policy compliance is not validated (M5).
- Credential detection is pattern-based.
- The document list on the planner is fetched once (reload after indexing finishes).
- Planning is synchronous.
- Plan quality depends on the model.

### M3.1 Planner intelligence and reliability (2026-11-28)

**Root cause of the reported failure** (“clean the data, I want relevant columns only”, sales
dataset with 14 columns, qwen2.5:3b, 3 calls, 13,504 tokens, 27.4 s, stored `invalid`).
Diagnosed from the stored version, not assumed:
1. **Ambiguity was never surfaced.** “Relevant columns” is undefined, so the model guessed four
   columns and silently dropped ten.
2. **Ordering error cascade.** `select_columns` came first, so 14 of the 16 findings were the
   same root cause (dropped columns used later). The other finding was a type error
   (`trim_whitespace` on integer `Product_ID`).
3. **Feedback and context design.** Each correction listed every symptom separately and
   appended the whole conversation (prompt 1.3 k → 3.8 k → 5.8 k tokens).
4. **No repeated-failure detection.** Attempts 2 and 3 produced identical 833-token outputs.
5. **Model size was secondary.** qwen3.5:4b with thinking also put `select_columns` first and
   guessed columns. It did not ask.

**Implemented:** clarification-first planning (deterministic, schema-aware; answers resolved to
code-built steps; zero-inference plans when answers suffice) · native Ollama provider
(JSON-schema `format`, `think`, `num_ctx`, runner-crash retry) with qwen3.5:4b as the local
default · `unsupported` status · context pre-flight budget, truncation and overflow handling ·
bounded correction context, grouped feedback · repeated-output stop · deterministic
`select_columns` repair and subsumption of duplicate steps · migration `0009` · Pipeline Builder
clarification form (suggested answers, All/Suggested/None, custom text, progress and errors),
`unsupported` and early-stop states · reusable eval suite `apps/api/evals/pipeline_planning.py`.

**Evaluation** (16 cases, real qwen3.5:4b via Ollama 0.40.19, RTX 5070 8 GB, `num_ctx` 8192):

| | think off (default) | think on |
|---|---|---|
| passed | 16/16 | 14/16 |
| clarification accuracy | 1.00 | 1.00 |
| structural validity of valid plans | 1.00 | 1.00 |
| semantic correctness | 1.00 | 0.90 |
| correction success | 1.00 (2/2) | 0.00 (0/1) |
| model calls | 15 | 14 |
| tokens | 27,353 | 33,537 |
| median / total latency | 3.2 s / 58 s | 11.5 s / 174 s |
| truncations | 0 | 0 |

**The original scenario now**, verified in Chrome:
- The clarification arrives at once, with 0 calls and 0 tokens.
- Accepting the suggestions gives a valid plan with 0 calls in 0.0 s: trim text columns,
  remove exact duplicates, keep the 13 columns and drop only `Region_and_Sales_Rep` (user
  choice).
- Adding “Discount must be between 0 and 1” gives a valid plan with 1 call, 1,643 + 620 tokens
  and 8.2 s.

**Remaining limitations:**
- Detection is pattern-based and intentionally narrow. Ambiguity it misses relies on the model,
  which asked in 1/1 eval case.
- Unsupported requirements usually took 2 calls with thinking off.
- Revisions do not re-apply earlier clarification answers deterministically (the previous plan
  carries them).
- During this work Ollama's runner crashed intermittently with `std::bad_alloc` while the host
  was out of committable memory (system commit ≥ 97% from other applications). The provider
  retries once and the eval records provider errors, but planning still needs enough free host
  memory: about 6 GB for the qwen3.5:4b runner.

## M4 — Code generation

Scope: deterministic compiler from spec → pandas Python, SQL (where applicable), YAML
export; PySpark backend design; read-only code view in UI; edits go through the spec.

Acceptance: golden-file tests per operation; identifiers quoted, values parameterised.

**Status: Done (2026-11-29).** Details: [compiler.md](compiler.md); decisions D55-D59.

Delivered:
- `app/compiler/`: hand-off only via `spec_for_compilation`; spec-version check; M3 validator
  and schema flow re-run on every compile; explicit capability matrix; targets `pandas`,
  `sql` (PostgreSQL ≥ 15), `pyspark`, `yaml`; bundled runtimes; reproducible zip packages with
  `spec.json`, `manifest.json` (provenance, review block, bindings, dependencies, file hashes,
  warnings) and `README.md`. All 11 operations on every target, with rejected (never
  approximated) combinations listed in compiler.md §3.
- Artifacts: model + migration `0010`; compile (idempotent per version/target/compiler),
  list/support, detail with all package files, package download (blocked for review-required),
  delete (frees quota); object storage keys `ws/<ws>/artifacts/...`, sha256 re-check, count and
  size limits, upload rate-limit bucket, writer role for compile/delete.
- Review restriction: `requires_review` versions compile for inspection only; package `409
  review_required`; generated pandas/PySpark/SQL code refuses to run with no override.
- UI: Code generation card in the Pipeline Builder (target tabs with capability/verification
  info and exact unsupported reasons, highlighted read-only preview of code + README/manifest/
  spec, copy/download file, package download, provenance, warnings, review lock, delete).
- Eval: `--suite holdout` (8 cases not used for tuning) and per-plan compile coverage.

Verification (2026-11-29):
- `scripts/verify.ps1`: ruff, mypy strict, pytest 664 passed / 26 skipped (opt-in
  integration), web typecheck, lint, build. Web unit tests 45/45.
- Execution: 11 semantic cases (every operation, null handling, dedupe first/last, fills,
  casts, fail_pipeline, quality threshold, hostile identifiers/literals, schema-only decimal)
  run through the generated pandas package and the generated SQL on PostgreSQL 17; SQL results
  equal the expected rows and the pandas results. The shipped SQL scripts also run unmodified
  through the real `psql` client (3 cases). `DATAPILOT_INTEGRATION=1`: 54/54 compiler tests.
- PySpark: compile-only (no Java/Spark installed): AST parse, literal-only calls, structure.
  Not execution-verified.
- Live stack walkthrough (API + PostgreSQL + object storage; HTTP calls in the UI's sequence):
  schema-only and uploaded-dataset sources → deterministic clarification (0 model calls) →
  valid v2 → all 4 targets compiled, idempotent re-compile, packages downloaded and
  hash-checked (spec hash = manifest = `spec.json`), no internal paths, delete + recompile
  reproduced identical bytes, cross-workspace 404 on read/download/delete/compile, missing CSRF
  header 403, compile rate limit 429 observed after 30 calls. Downloaded pandas and SQL
  packages run on a synthetic CSV gave equal values (float text formatting differs, as
  documented); schema-only and dataset packages gave byte-identical output.
- Held-out planning (qwen3.5:4b, thinking off): 6/8 passed; outcome accuracy 8/8; the 2
  failures are semantic model errors (cast to `timestamp` instead of `date`; EU filter without
  the date bound). Not tuned on. Every valid holdout plan compiles to all 4 targets.
- Real Chrome walkthrough **not run**: the Claude in Chrome extension was not connected. The UI
  is covered by component tests and the live HTTP walkthrough above.

Fixed during verification: 1.0.0 `load_input.sql` used `:'input_file'` inside `\copy`, which
real psql does not expand (driver-based tests stripped meta-commands, so they missed it); now
reads from stdin. SQL review guard added; an environment override of the review guard removed
from the runtimes. Compiler bumped to 1.1.0.

Limitations: PySpark compile-only; SQL is PostgreSQL-only; float text formatting is
engine-specific; compilation does not prove policy compliance (M5); schema-only plans cannot
run inside DataPilot until binding exists (M6); older-compiler artifacts count toward quota
until deleted.

**M5 readiness: ready.** M5 can consume `analysis.analyze` (schema flow, capability issues) and
stored artifacts/manifests for generated-code checks; approval (M6) must check
`requires_review` and the artifact's `spec_hash`.

## M4.1 — Proactive data intelligence and adaptive planning

### M4.1 status (2026-11-29) — implemented and verified

Delivered ([intelligence.md](intelligence.md)): deterministic, bounded record-level analysis
(`app/intelligence/analysis.py`: composites verified by exact reconstruction, duplicate columns,
encodings, guarded functional dependencies, constant/near-constant, correlation, pairwise
arithmetic relations, ISO/non-ISO dates, identifiers, currencies, percentages, outliers,
negatives, missing/co-missing, duplicate rows, whitespace, case variants); schema-only
observations labelled hypotheses (`metadata.py`); objective-aware recommendations with
evidence, impact, information loss, approval flag, alternatives and unsupported reasons
(`recommend.py`); recommendation questions in the M3.1 clarification flow with no preselected
consequential answers; explicit drop/keep instructions; deterministic enforcement and the
accepted-decision coverage check (`decisions.py`); decisions carried across revisions; stale and
conflicting answers refused; `nothing_accepted` instead of inventing changes; tenant-scoped cache
(`datasets.intelligence`, migration 0011); `GET /datasets/{id}/intelligence`, `POST
/pipelines/recommendations`, `objective`/`target_column` on plans; Dataset Workspace
"Intelligence" tab, recommendation decision cards, approved-transformation summary and objective
selector in the Pipeline Builder. Compiler unchanged.

Verification (2026-11-29): `scripts/verify.ps1` green; vitest 48/48; integration (real
PostgreSQL) 26/26; `evals.data_intelligence` (5 tuned + 2 held-out synthetic datasets, held-out
not tuned): recall 1.0 on 29 expected findings, 0 forbidden claims, recommendation relevance 1.0,
0 forbidden recommendations, every option compiles on all 4 targets, max analysis 50 ms; LLM
planning held-out suite unchanged at 6/8 (same two model errors as M4). Live HTTP run on real
PostgreSQL/storage/Ollama (browser extension unavailable): the original sales scenario now yields
evidence-backed decisions with 0 model calls, a deterministic 13-column plan that compiles on all
targets and whose pandas package runs; an explicit removal through qwen3.5:4b is represented;
isolation 404, CSRF 403.

Before → after (sales_data, "Prepare this dataset for sales analysis"): M3.1/M4 detected no
ambiguity and sent the request to the model with no redundancy evidence; M4.1 asks "Remove the
derived column Region_and_Sales_Rep?" (rebuilt exactly on 1,000/1,000 rows), "Convert Sale_Date
to a date?" and a Discount range check, and discloses the unsupported `Sales_Amount = Quantity
× Unit_Price` consistency rule. An explicit removal the model omits is now enforced and verified.

Limitations: pairwise arithmetic only; heuristic semantic labels can mislabel (money `discount`
0–5 read as a 0–100 percentage); analysis runs in the API thread pool (bounded, not killable);
rule-based recommendations (no LLM semantic step); narrow instruction parsing; no policy check of
decisions (M5).

**M5 readiness: GO.** M5 can consume `planning.decisions`/`coverage`, the intelligence report
and the unchanged M4 artifacts.

### M4.1 refinement (2026-12-03) — failure policies, metrics, UX

Delivered: spec 1.1 pipeline-level failure policies (pipeline-specification §3.6;
`app/pipelines/quality.py`), persisted in immutable versions, preserved across revisions and
clarification rounds, deterministic policy-only revisions, policy-backed floor; compiler 1.2.0
(pandas, PostgreSQL SQL, PySpark, YAML) with run status/warnings, exact basis-point thresholds,
rejected-record `affected_column` + `original_record`, separate filtering/deduplication counts;
spec 1.0 versions unchanged (hash, legacy check). Backend-measured planning timings
(`planning.timings`, ms precision) and explicit zero-token usage for deterministic runs;
Pipeline Builder "Data quality & failure policy" section (selector, exact counts, change-policy
revision) and updated headers; composite-column recommendation wording bound to evidence.
See the completion report in the session for verification details.

## M5 — Pipeline validation, policy compliance and execution readiness

### M5 status (2026-12-03) — implemented and verified

Delivered ([validation.md](validation.md)): `app/validation/` (extract, coverage, semantic,
oracle, synthetic, impact, engine; validator 1.0.0), `PipelineValidationReport` + migration
`0012`, `POST/GET /pipelines/{id}/versions/{v}/validation`, `GET /pipelines/{id}/validations`,
settings `VALIDATION_SQL_URL` / `VALIDATION_MAX_CONCURRENT`, Pipeline Builder "Validation &
readiness" workspace (outcome, separated checks, blocking/review issues with suggested revision
instructions, requirement and policy coverage with evidence, synthetic runs and fixtures, impact,
limitations), `evals/validation.py` (dev/holdout + mutation sensitivity) and M5 verdicts in
`evals/pipeline_planning.py`. Synthetic testing found a real pandas runtime bug (empty frames)
fixed in compiler 1.2.1.

Remaining (honest): extraction is pattern-based (no LLM extraction); policy compliance covers
cited excerpts/notes only; synthetic runs execute on the API host as bounded subprocesses (the
M6 sandbox is the real boundary); PySpark compile-only.

**M6 readiness: CONDITIONAL GO** — M6 approval must require a non-stale `ready_for_approval`
report whose bindings match the artifact being executed, and must run in the sandbox.

## M6 — Pipeline execution

### M6 status (2026-12-03) — done, released as v0.6.0

Delivered ([execution.md](execution.md)):
- **Approvals.** Approvals are bound to the following, and revocable with a TTL:
  - the version, spec hash and artifact, plus the package sha256;
  - the target, and the compiler and validator versions;
  - the report id and digest, and the policy context;
  - the dataset and its checksum, the limits and the failure policy;
  - the approver.
- **Re-checks.** Approvals are re-checked at submission. The worker re-checks again before the
  run: package hash and zip structure, deterministic recompile, input re-hash.
- **Review resolutions.** An allowlisted set of review findings can be resolved with a recorded
  note.
- **Runtime binding.** Covers registered and schema-only plans, with no guessed mappings.
- **Docker runner.** `infra/runner/Dockerfile`, `app/execution/sandbox.py` and
  `sandbox_runner.py`, with:
  - no network, a read-only root filesystem, cap-drop ALL and no-new-privileges;
  - uid 10001, and pids, memory, CPU, tmpfs, timeout and output limits;
  - no Docker socket and no secrets.
- **Synthetic validation.** M5 synthetic pandas runs moved into the sandbox (validator 1.2.0).
- **Dispatch.** RQ worker (`app/execution/worker.py`, Windows `SimpleWorker`) with:
  - durable dispatch, idempotent claiming, heartbeats and stale recovery;
  - bounded retries, cancellation, orphaned-container cleanup and output retention.
- **Failure policies and outputs.** All four failure policies plus legacy 1.0, measured metrics,
  output contract checks, outputs in object storage, and save as dataset with provenance.
- **Storage.** Migration `0013`: `pipeline_review_resolutions`, `pipeline_approvals`,
  `pipeline_executions`, and `datasets.source_execution_id`.
- **API.** REST endpoints with pagination, `Idempotency-Key`, roles, CSRF, the `execute` rate
  bucket, concurrency and queue quotas, and storage quota.
- **UI.** Execution Workspace in the Pipeline Builder (stages, binding, approval, run, polling,
  results, rejected records, logs, downloads, history), plus dataset provenance.
- **Validator 1.2.1.** Recommendation decision summaries no longer authorize steps or become
  requirements (a defect found by the live Scenario A run).

Verified live: scenarios A–E in [execution.md §10](execution.md). Sales_data produced
1,000 × 13 with zero model calls during execution.

Refinements after manual verification:
- **Validator 1.2.2.** Constraint ids are unique per report.
- **Validator 1.3.0.** Historical spec 1.0 and revision-aware checks:
  - imperative not-null checks, including a required pipeline failure;
  - "preserve all other values" resolved from the schema;
  - `preserve_steps` and `step_order` checked against the earlier version;
  - legacy failure-policy counts that mirror the runtime.
- **Execution Workspace.** The effective limits and the next required step are shown before
  approval. Review findings are split into those a reviewer can confirm and those that need a
  revision.
- **CORS.** `Idempotency-Key` is allowed and `Content-Disposition` is exposed. The preflight
  for running a pipeline had failed in the browser.

Confirmed by the user (manual browser verification, 2026-12-03):
- A spec 1.1 pipeline and a historical spec 1.0 pipeline were each validated, approved and
  executed.
- Each produced 1,000 rows × 13 columns with 0 rejected records in about 1.3 s.
- The CORS preflight succeeds.
- The output preview and saving the output as a managed dataset work.
- The historical failure policy (5%, 50 permitted, failure at 51) is preserved.

Automated:
- 1,043 backend tests passed, 56 skipped.
- 75/75 frontend tests passed.
- `evals.validation` showed 0 false approvals.
- Live execution scenarios A–E passed.
- 31/31 Docker isolation tests passed. They ran before the later refinements, which did not
  change the sandbox or runner code.

Not verified:
- The Docker isolation suite was not re-run after the refinements, because that code did not
  change.
- Spec 1.0 runs that actually exceed the 5% threshold were not run in the browser. This is
  covered by runtime unit tests.
- PySpark has no runtime. There is no multi-node or production-like deployment test.

Remaining production limitations:
- Managed execution covers pandas and CSV only. SQL and PySpark run externally.
- Docker is not a hard boundary between hostile tenants: use dedicated hosts or gVisor/Kata.
- The worker host is privileged, because it has Docker access.
- Requirement extraction is deterministic but pattern-based. Unrecognized wording falls back
  to review (`not_parsed`).
- Scheduling and monitoring arrived in M7 (below).
- The P1 launch items in `saas-architecture.md` remain open.

## M7 — Orchestration, observability, scheduling, lineage and operational intelligence

### M7 status (2026-12-04): implemented and verified; released as v0.7.0 (2026-12-06)

The design is in `docs/operations.md`.

- **Operations Center** (`/operations`): overview, executions, schedules, lineage, quality and
  alerts tabs; an alert bell in the shell; visibility-aware polling. It is linked from the
  Pipeline Builder (schedule panel, run links, `?pipeline=&version=` deep link), from dataset
  detail (lineage, runs) and from run details. `/monitoring` redirects to it.
- **Scheduling (Mode A)**: once, interval, daily, weekly and 5-field cron in IANA time zones with
  DST rules.
  - A durable occurrence ledger, `SKIP LOCKED` row locks, claim leases and at most one run per
    occurrence.
  - Misfire handling (`skip`/`run_latest`) and overlap skip.
  - Submission goes through the M6 execution service. Expiry, revocation, stale validation,
    policy change, changed input or lost membership **blocks** the schedule; re-authorization
    means attaching a fresh approval and then explicitly resuming.
- **Mode B**: detection of newer candidate data only; nothing is re-bound.
- **Measurements**: persisted row and duration columns, stage timings, output null counts.
  Infrastructure retries now use exponential backoff with jitter (`next_attempt_at`). User
  retries are new runs, offered only for transient failures, with the eligibility explained.
- **Lineage**: a bounded graph built from real provenance (deleted inputs kept from bindings,
  planned edges marked) and column lineage from allowlisted operations.
- **Quality**: trends, rejection reasons, schema changes between runs and schema comparison, with
  no inferred renames. Monitoring rules are kept separate from failure policies.
- **Alerts**: in-app only, deduplicated by fingerprint, acknowledged and resolved by people or
  resolved automatically when the condition clears.
- **Analytics**: configured limits against measured usage (memory and CPU reported as not
  measured) and tenant-safe component health.
- Migration `0014`. No model calls. No new runtime services beyond the scheduler process.

Verification:

- 1101 backend tests pass, including 55 operations tests and the CORS preflights for the new
  write endpoints. The Docker isolation suite (31 tests) was re-run.
- 91 frontend tests pass.
- Migration upgrade, downgrade and re-upgrade were checked on a backed-up development database.
- A live run covered scenarios A-J (API, Docker worker and scheduler), and 35 headless-browser
  checks passed. See `docs/operations.md` §10.

**Refinement (2026-12-05).**

* Intelligence 1.1.0 detects partially valid date columns with exact counts.
* Validator 1.4.0 checks invalid-value handling of casts, prohibited and unrequested operations,
  and the output name.
* New plans drop provably redundant projections.
* The binding view separates schema compatibility from dataset authorization.
* Schema history reports insufficient history; pipeline labels are disambiguated.
* The API client classifies aborts and timeouts during the body read.

The version bump makes earlier reports stale and earlier approvals invalid. A re-validation and
a fresh approval are needed, and a blocked schedule must then be resumed explicitly. Details are
in `docs/validation.md` §10, `docs/intelligence.md` and `docs/operations.md`.

**Final regression (2026-12-06).** `scripts/verify.ps1` passed: 1129 backend tests passed and 56
opt-in integration tests were skipped. All 98 frontend tests passed. Ruff, mypy, typecheck, lint
and the build are clean. The user verified the quality test and the scheduling, approval and
monitoring flows by hand. Details, skip reasons and the evidence split are in
`docs/operations.md` §10.

Not in M7: Prometheus/Grafana export, external notifications, Mode B execution, and measured
memory and CPU.

## M7.5 — Premium frontend and professional user experience

Status: approved and released as v0.7.5 on 2026-12-07. Frontend only; no backend file changed.

Design history (2026-12-06):

1. Pass 1 (tokens and form polish) was judged insufficient.
2. Pass 2 is the substantial redesign and the chosen design. It includes:
   - a grouped, collapsible, sticky navigation shell with a command palette (Ctrl K) and light and dark themes;
   - a real-data dashboard;
   - Pipeline Studio with stage navigation, a sticky saved-pipelines panel, an interactive workflow canvas, contextual inspectors, a guided plan form and a rejected-record inspector;
   - a dataset explorer and intelligence evidence cards;
   - lineage focus, alert grouping and the auth layout.
3. Pass 3 (a graphite/violet three-panel workbench) was rejected by the user.
   - It was reverted to pass 2 without destructive git commands.
   - Pass 3 is preserved outside the repository in `D:/DataPilotAI-backups/m75-pass3-*`.
   - None of its functional fixes applied to the pass-2 code: the keyboard-shortcut handler and canvas arrow-key navigation exist only in pass 3.

Pipeline Studio layout refinement (2026-12-07, approved):

- The plan summary moved below the saved-pipelines list in the sticky left column, which scrolls
  internally. Below 1024px, or with the list hidden, the summary appears under the workflow.
- The workflow canvas uses the full content width. Its height is about 62% of the viewport and
  grows up to 75% when that avoids scrolling. The initial zoom is never below 75%; Fit may go
  to 50%.
- Long workflows wrap onto rows, with a connector between rows, so there is no horizontal
  scrollbar.
- There is a real full-screen toggle.
- Node details open in a drawer over the canvas, which closes with Esc.

Hosted frontend (Vercel) readiness:

- A production build never falls back to `http://localhost:8000`. Without
  `NEXT_PUBLIC_API_BASE_URL`, every API call fails fast with `api_unavailable`, and the app shows
  "not configured for this deployment" with a retry button.
- A hosted page also refuses a loopback API address (`lib/api/client.ts::apiUnavailableReason`).
- The development fallback to the local API applies only in `next dev` and tests.

Original planned scope:

- a unified enterprise design system with professional light and dark themes;
- intuitive application navigation and guided Pipeline Builder workflows;
- interactive dataset inspection and improved data-quality visualizations;
- actionable intelligence recommendations;
- professional execution monitoring and interactive lineage exploration;
- better rejected-record inspection;
- the alert and notification experience;
- contextual help and progressive disclosure;
- meaningful motion and microinteractions;
- accessibility and responsive layouts.

Constraints: M7.5 changes the frontend only. It must preserve the existing backend contracts,
security boundaries and functional behaviour: no new data paths, no weakened approval, validation
or isolation, and no fake metrics or controls that do nothing (CLAUDE.md §5 UI principles).

## M8 — Production deployment and security hardening

Known starting points from M7.5:

- The hosted frontend needs a reachable HTTPS API.
- That API must list the frontend origin in `CORS_ORIGINS`.
- The API and frontend must be same-site, for example `app.example.com` and
  `api.example.com`. The session cookie is `SameSite=Lax`, so a `*.vercel.app` frontend cannot
  use an API on another site.

Scope: end-to-end flows, Dockerfiles for api/worker/web, full Compose stack, GitHub Actions
CI (lint, types, tests, build), AWS deployment plan (ECS/RDS/ElastiCache/S3), security and
performance review. Images and Compose must stay cloud-neutral so M9 can reuse them.
It also closes the P1 launch items in `docs/saas-architecture.md` and adds production security
hardening (configuration validation, monitoring of the deployed stack, secrets handling).

### M8 status (in progress, branch `feat/production-deployment`)

Runbook: [deployment.md](deployment.md). Hosted on free plans only (no payment method on any
account).

Implemented and tested locally:

- Same-origin proxy (`apps/web/src/proxy.ts`) instead of a shared parent domain. It resolves the
  cross-site cookie problem above without buying a domain (D84).
- PostgreSQL vector store `PgVectorStore` (migration 0015) and ONNX embeddings (`fastembed`).
  The ONNX vectors are identical to the PyTorch model's (cosine 1.000000), and the model id is
  unchanged.
- Verified TLS to PostgreSQL and Redis.
- `local-ml` dependency group, so hosted builds carry no PyTorch or Chroma.
- Public sign-up safeguards:
  - Email verification and password reset (Brevo).
  - Cloudflare Turnstile.
  - Per-IP and per-address limits.
  - Daily deployment-wide caps on sign-ups, emails and AI requests.
  - Production guards: registration stays closed unless every safeguard is configured.
- External AI consent (D85): workspaces are retrieval-only with an external provider until an
  owner or admin opts in. The server enforces it for answers and for policy content in planning.
- Accurate unavailability: managed execution (`EXECUTION_SANDBOX=disabled`) and scheduling
  (`SCHEDULING_ENABLED=false`, D86).

Local regression (2026-12-08):

- Backend: 1149 passed, 57 skipped. One Docker cancellation timing flake under memory pressure;
  it passes 3/3 alone, and the sandbox code is unchanged.
- pgvector integration: passed.
- Web: typecheck, lint, 112 tests and build passed.

Open before M8 can be called complete:

- Provision Render, Neon, Upstash, B2, Groq, Brevo, Turnstile and UptimeRobot (needs account
  credentials).
- Live measurements (memory, cold start, latency) on the Render instance.
- The live end-to-end workflow verification.
- Enabling public registration once every safeguard is verified live.
- CI, Dockerfiles and the AWS plan from the original scope are not part of the free-tier
  deployment.

## M9 — Private enterprise deployment (self-hosted)

Scope: installable private deployment (Helm chart and/or Compose bundle, air-gapped images,
offline model and embedding weights), enterprise SSO (OIDC/SAML) and SCIM provisioning behind
the existing auth service, private inference profiles (OpenAI-compatible self-hosted servers,
GPU sizing), private object/vector storage (MinIO, pgvector), execution on customer
infrastructure, governance (audit log export, data-retention policies, admin policy controls such
as disabling raw uploads per workspace), backup/restore and upgrade runbooks, and a production
config profile that validates private endpoints without weakening SaaS checks.

Acceptance: a clean install with no outbound network completes the M1-M6 flows end to end;
SSO and role mapping verified against a reference IdP; no telemetry or data leaves the
deployment unless configured.
