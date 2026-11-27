# DataPilot AI — Implementation Roadmap

Status values: **Done**, **In progress**, **Not started**. Update this file in the same
change that moves a milestone.

| Milestone | Status | Depends on |
|-----------|--------|------------|
| M0 Foundation and architecture | **Done** | — |
| M1 Dataset management | **Done** (unit, UI and live PostgreSQL verified) | M0 |
| M2 Enterprise Knowledge Assistant | **Implemented** — live LLM citations and PostgreSQL verified | M0 (M1 storage patterns) |
| M2.5 SaaS Foundation (auth, workspaces, isolation, quotas) | **Done** — A/B (auth, workspaces, isolation) and C (rate limits, quotas, AI metering, object storage) implemented and verified. P1 items remain before public launch | M2 |
| M3 Autonomous pipeline planning | Not started | M1, M2, **M2.5** |
| M4 Code generation | Not started | M3 |
| M5 Pipeline validation | Not started | M3, M4 |
| M6 Pipeline execution | Not started | M5 |
| M7 Monitoring and observability | Not started | M6 |
| M8 Integration and deployment | Not started | M1–M7 |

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

## M4 — Code generation

Scope: deterministic compiler from spec → pandas Python, SQL (where applicable), YAML
export; PySpark backend design; read-only code view in UI; edits go through the spec.

Acceptance: golden-file tests per operation; identifiers quoted, values parameterised.

## M5 — Pipeline validation

Scope: validation layers (structural, allowlist, schema flow, policy, generated-code checks,
optional sample dry run), findings model, UI report, feedback loop into M3 repair.

Acceptance: exhaustive negative tests; any error-severity finding blocks approval.

## M6 — Pipeline execution

Scope: approvals bound to spec hash, RQ queue + worker process, Docker sandbox (limits,
read-only inputs, no network except approved destination, non-root), logs and metrics
capture, output persistence, execution history UI.

Acceptance: execution impossible without matching approval; sandbox escape/limit tests;
failure paths recorded faithfully.

## M7 — Monitoring and observability

Scope: Prometheus metrics (API latency, execution counts/durations, rows processed/rejected,
LLM latency/failures), Grafana dashboards, data distribution snapshots and basic drift
indicators, execution dashboard in UI.

## M8 — Integration and deployment

Scope: end-to-end flows, Dockerfiles for api/worker/web, full Compose stack, GitHub Actions
CI (lint, types, tests, build), AWS deployment plan (ECS/RDS/ElastiCache/S3), security and
performance review.
