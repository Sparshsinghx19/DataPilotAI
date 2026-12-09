# Hosted deployment (M8)

The public SaaS edition runs on free plans: Vercel (web), Render (API), Neon (PostgreSQL with
pgvector), Upstash (Redis), Backblaze B2 (private object storage), Google Gemini free tier (LLM,
planning only), Brevo (email),
Cloudflare Turnstile (bot protection) and UptimeRobot (monitoring). The same codebase still runs
locally (Docker Compose, Ollama, Chroma) and on private infrastructure (M9): every hosted choice
sits behind an existing Protocol or setting.

## 1. Architecture

```
Browser ──HTTPS──> Vercel (Next.js, sin1)
                     │  /api/v1/* → src/proxy.ts (same origin; first-party session cookie)
                     ▼
                   Render web service (FastAPI, Ohio, free: 512 MB, sleeps after 15 min)
                     ├── Neon PostgreSQL + pgvector, us-east-2 (TLS)       system of record + vectors
                     ├── Upstash Redis (TLS)                               rate limits, global caps
                     ├── Backblaze B2 (S3 API, private bucket, SSE)        uploads, artifacts
                     ├── Google Gemini (OpenAI-compatible)                 planning only, no document content
                     ├── Brevo                                             verification and reset email
                     └── Cloudflare Turnstile                              sign-up and recovery checks
```

Why a same-origin proxy: the API session cookie is `HttpOnly`, `Secure`, `SameSite=Lax` and
`__Host-` prefixed. A `*.vercel.app` page cannot use a cookie set by `*.onrender.com` (different
sites). The Next.js proxy forwards `/api/v1/*` to the API, so the browser only ever talks to the
web origin and the cookie is first-party. No CORS wildcard, no `SameSite=None`, no token in
JavaScript. The API's CSRF guard still checks the browser's `Origin` header against
`CORS_ORIGINS` (the web origin). The proxy authenticates itself with `PROXY_SHARED_SECRET` and
forwards the platform-observed client IP (`X-DataPilot-Client-IP`), which the API trusts only
with the exact secret (per-IP rate limits apply to the real visitor). Client-supplied copies of
those headers are discarded by the proxy.

## 2. What runs where, and what is disabled

| Capability | Hosted (free) | Why |
|---|---|---|
| Accounts, workspaces, isolation | Yes | API + PostgreSQL |
| Datasets, profiling, intelligence | Yes (4 MB per file) | API; sized for 512 MB |
| Documents, indexing, retrieval | Yes (4 MB per file) | ONNX embeddings in the API, pgvector |
| AI answers (Knowledge Assistant) | **No**: retrieval-only | The free Gemini tier may use prompts; document content is never sent (§5) |
| Schema-only / dataset planning | Yes, without policy documents/notes | Gemini; requirement and schema metadata only, no records |
| Validation, compilation, packages | Yes | Deterministic; synthetic code runs need a sandbox (see below) |
| Approvals | Yes | Recorded; execution itself is unavailable |
| Managed execution | **No** (`EXECUTION_SANDBOX=disabled`) | Needs the Docker runner (`infra/runner`) with no network, read-only, cap-drop; Render free has no Docker and no worker process |
| Scheduling | **No** (`SCHEDULING_ENABLED=false`) | Needs the always-on scheduler process; free plans have none. Create/resume are refused (503 `scheduling_unavailable`) |
| Synthetic pandas runs in validation | Skipped | Generated code never runs in the API process (CLAUDE.md §6.1); oracle, coverage, policy and semantic checks still run |

Enabling execution and scheduling needs: one always-on Linux host with Docker (runner image
`datapilot-runner:1`), running `python -m app.execution.worker` and
`python -m app.operations.scheduler` against the same PostgreSQL, Redis and storage, then
`EXECUTION_SANDBOX=docker` and `SCHEDULING_ENABLED=true` on the API. Never run the runner on the
API host and never mount the Docker socket into the API.

## 3. Environment variables

API (Render). Secrets are set in the Render dashboard/API, never committed.

| Variable | Value | Secret |
|---|---|---|
| `APP_ENV` / `LOG_FORMAT` | `production` / `json` | |
| `CORS_ORIGINS`, `PUBLIC_APP_URL` | web origin, `https://…` | |
| `PROXY_SHARED_SECRET` | 48+ random bytes, also set on Vercel | yes |
| `POSTGRES_HOST/USER/PASSWORD/DB`, `POSTGRES_SSL=true` | Neon direct endpoint | password |
| `REDIS_HOST/PASSWORD`, `REDIS_SSL=true` | Upstash TCP endpoint | password |
| `VECTOR_BACKEND=pgvector`, `EMBEDDING_BACKEND=onnx` | | |
| `STORAGE_BACKEND=s3`, `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | B2 private bucket, bucket-scoped key | keys |
| `LLM_PROVIDER=gemini`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_EXTERNAL=true`, `LLM_DOCUMENT_CONTENT_ALLOWED=false`, `LLM_PROVIDER_LABEL=Google Gemini` | | key |
| `GLOBAL_AI_REQUESTS_PER_DAY` | below the provider's daily allowance | |
| `REGISTRATION_ENABLED`, `REQUIRE_EMAIL_VERIFICATION=true`, `EMAIL_BACKEND=brevo`, `BREVO_API_KEY`, `EMAIL_FROM_ADDRESS` | | key |
| `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET_KEY` | | secret key |
| `GLOBAL_REGISTRATIONS_PER_DAY`, `GLOBAL_EMAILS_PER_DAY` | `50`, `250` | |
| `EXECUTION_SANDBOX=disabled`, `SCHEDULING_ENABLED=false` | | |

`render.yaml` lists every variable with the hosted defaults (quotas sized for 512 MB).

Web (Vercel, project root `apps/web`):

| Variable | Value | Exposed to browser |
|---|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | `/` (same-origin proxy) | yes (not secret) |
| `API_PROXY_TARGET` | Render service URL | no |
| `API_PROXY_SECRET` | same value as the API's `PROXY_SHARED_SECRET` | no |

## 4. Startup guards (production)

The API refuses to start in production unless: CORS and `PUBLIC_APP_URL` are https; the session
cookie is Secure; logs are JSON; the LLM URL is https; pgvector and S3 storage are configured;
database and Redis connections use verified TLS (non-local hosts); passwords are not
placeholders; the process sandbox is not used; an external LLM has a global daily cap; console
email is not used; and **public registration is enabled only with** email verification, a real
email backend, Turnstile and global daily sign-up and email caps.

## 5. Privacy: external AI provider (Google Gemini free tier)

Groq authentication could not be made to work, so the hosted edition uses Google Gemini's free
tier through its OpenAI-compatible endpoint (`LLM_PROVIDER=gemini`, `app/knowledge/llm.py::
GeminiProvider`). Google may use free-tier prompts and responses to improve its products, so the
deployment sets `LLM_DOCUMENT_CONTENT_ALLOWED=false`. The server enforces this on every request:

- Knowledge Assistant: always **retrieval-only** (matching passages with citations, no model
  call, `status: "retrieval_only"`). Consent cannot be turned on (409 `consent_unavailable`) and
  a consent stored earlier is ignored.
- Planning that asks for policy documents or includes policy notes is refused
  (403 `policy_content_not_allowed`). Planning without them sends the requirement text, the
  clarification answers and schema metadata (column names, types, null %, distinct counts;
  for schema-only sources, declared numeric/date ranges). Credential-shaped text is rejected
  before any call (`app/pipelines/privacy.py`). Users should not type personal or confidential
  data into requirements; the context preview (`POST /pipelines/context-preview`) shows exactly
  what is sent.
- Never: dataset records, sample values, document excerpts or whole documents. Embeddings are
  computed inside the API (ONNX), not by a provider.

AI answers return when a privacy-preserving provider is configured (a paid tier with no training
use, or a private model, M9): set `LLM_DOCUMENT_CONTENT_ALLOWED=true`; the per-workspace consent
gate then applies as before.

Gemini specifics: thinking off maps to `reasoning_effort: "minimal"` (accepted by 2.5 and 3.x
models; `"none"` is refused by 3.x lite). Gemini ignores JSON-schema `patternProperties`, which
emptied the `casts`/`mapping` maps; the provider rewrites them to `additionalProperties` in the
decoding grammar only, and the reply is still validated against the full Pydantic model.
Model selection and evaluation results: §7.

## 6. Procedures

Deploy: push to `main` (Render and Vercel deploy automatically). Render runs
`alembic upgrade head` before starting the server (no pre-deploy step on the free plan).

Migrations: additive and idempotent. Migration 0015 creates the `vector` extension and tables
where available. On a database migrated before the extension existed, run
`uv run python -m app.knowledge.pgvector_setup`.

Rollback: Render → service → Deploys → redeploy the previous commit; Vercel → Deployments →
promote the previous deployment. Database migrations are additive; roll back schema only with
`alembic downgrade` after a backup.

Backups: Neon free keeps point-in-time history for its restore window (6 hours on the free
plan): restore by branching from a past timestamp in the Neon console. B2 buckets keep file
versions per lifecycle rule. For anything beyond the window, export with
`pg_dump --no-owner` to private storage.

Monitoring: UptimeRobot checks the web origin and `/api/v1/health/live` through the proxy every
5 minutes, with email alerts on down and recovery. A free Render service sleeps after 15 minutes
without traffic and takes up to a minute to wake; monitor checks are real availability checks,
not a keep-alive workaround, and their interval is the provider minimum.

Troubleshooting:

- `Insecure production configuration: …` at startup: the message lists every unmet guard.
- 503 `api_unavailable` from the web app: `API_PROXY_TARGET` not set on Vercel.
- 403 `csrf_failed` on writes: the web origin is missing from `CORS_ORIGINS`.
- 503 `rate_limiter_unavailable`: Redis unreachable; auth and writes fail closed by design.
- `vector_store_unavailable`: pgvector tables missing (`pgvector_setup`) or database down.

## 7. Free-tier limits and known limitations

See the M8 section of `docs/implementation-roadmap.md` for the current resource inventory and
measured performance. Free plans can change their terms; re-check them before relying on them.

### Gemini model selection (2026-12-08)

Measured with `uv run python -m evals.pipeline_planning --pause 10` (synthetic schemas and
policies only; nothing private), thinking off, after the `patternProperties` fix:

| Model | Tuned (16) | Holdout (8) | Structural validity | Semantic | False approvals |
|---|---|---|---|---|---|
| `gemini-3.5-flash-lite` (chosen) | 14/16 | 6/8 | 1.0 | 1.0 | 0 |
| `gemini-2.5-flash` | 12/16 | not re-run | 1.0 | 0.889 | 0 |

Misses for the chosen model: 503 "high demand" from Google (3 cases, after 3 retries) and one
case where the model asked a clarifying question instead of planning. Before the fix, every
`cast_types`/`rename_columns` plan failed with empty maps. `gemini-2.5-flash-lite` is no longer
offered to new keys. Free-tier per-minute limits are low: `GLOBAL_AI_REQUESTS_PER_DAY=200` stays
under the daily allowance, and a 429 is reported as `llm_rate_limited`, never retried silently.

