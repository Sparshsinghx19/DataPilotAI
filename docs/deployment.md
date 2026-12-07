# Hosted deployment (M8)

The public SaaS edition runs on free plans: Vercel (web), Render (API), Neon (PostgreSQL with
pgvector), Upstash (Redis), Backblaze B2 (private object storage), Groq (LLM), Brevo (email),
Cloudflare Turnstile (bot protection) and UptimeRobot (monitoring). The same codebase still runs
locally (Docker Compose, Ollama, Chroma) and on private infrastructure (M9): every hosted choice
sits behind an existing Protocol or setting.

## 1. Architecture

```
Browser ──HTTPS──> Vercel (Next.js, sin1)
                     │  /api/v1/* → src/proxy.ts (same origin; first-party session cookie)
                     ▼
                   Render web service (FastAPI, Singapore, free: 512 MB, sleeps after 15 min)
                     ├── Neon PostgreSQL 17 + pgvector (TLS verify-full)  system of record + vectors
                     ├── Upstash Redis (TLS)                               rate limits, global caps
                     ├── Backblaze B2 (S3 API, private bucket, SSE)        uploads, artifacts
                     ├── Groq (OpenAI-compatible)                          planning; answers on consent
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
| AI answers (Knowledge Assistant) | Opt-in per workspace | Groq is external: consent gate (§5) |
| Schema-only / dataset planning | Yes | Groq; no records ever sent |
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
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_EXTERNAL=true`, `LLM_PROVIDER_LABEL=Groq` | | key |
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

## 5. Privacy: external AI consent

With `LLM_EXTERNAL=true` (Groq), a workspace is **retrieval-only** until an owner or admin turns
on AI answers (Account → AI processing). The server enforces this on every request:

- Off: Knowledge Assistant answers list the matching passages with citations and call no model
  (`status: "retrieval_only"`). Planning that asks for policy documents or includes policy notes
  is refused (`external_ai_consent_required`); planning without them sends only the requirement
  and column names/types.
- On: the question and the few best-matching passages (bounded by `RAG_MAX_CONTEXT_CHARS`) are
  sent; policy excerpts are redacted for credentials first.
- Never: dataset records, sample values or whole documents. Embeddings are computed inside the API
  (ONNX), not by a provider.
- Revoking applies to the next request. Groq's data handling: enable Zero Data Retention in the
  Groq console (organisation Data Controls) where offered; otherwise Groq's standard retention
  applies. DataPilot cannot verify a provider's retention.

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
