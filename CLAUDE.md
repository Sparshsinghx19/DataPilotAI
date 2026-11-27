# CLAUDE.md — DataPilot AI engineering guide

Persistent guidance for contributors and Claude Code sessions. Read this first, then the
relevant file in `docs/`. Keep this file accurate when decisions change.

## 1. Project context

DataPilot AI is a **publicly deployed, multi-tenant SaaS** enterprise AI data engineering
platform (see `docs/saas-architecture.md`) with two capabilities:

1. **Enterprise Knowledge Assistant** — RAG over uploaded documentation; answers must be
   grounded and cite sources.
2. **Autonomous Pipeline Builder** — natural-language requirement → structured pipeline
   specification (validated, allowlisted operations) → generated code → validation →
   **human approval** → execution in a restricted container → monitoring.

It is not a chatbot wrapper. The LLM *proposes* structured specifications; deterministic
backend code validates, compiles, and executes them.

Current state: **Milestones 0-2 implemented** and **M2.5A/B implemented** (first-party auth,
personal workspaces, tenant isolation across datasets/documents/vectors/conversations; verified
against live PostgreSQL, Redis, ChromaDB and Ollama) and **M2.5C implemented** (rate limits,
workspace quotas, AI usage metering, local/S3 object storage). Services touching tenant data
take a `WorkspaceContext` (`app/core/context.py`); file I/O goes through
`app/db/object_storage.py`; LLM calls for a workspace go through `app/services/usage.py::MeteredLLM`.
Next: M3 (only when asked); P1 items in `docs/saas-architecture.md` remain before launch. Check `docs/implementation-roadmap.md` before assuming
anything exists.

## 2. Architecture (summary — details in docs/architecture.md)

- `apps/web` — Next.js 16 App Router UI. Calls the API directly from the browser
  (`NEXT_PUBLIC_API_BASE_URL`, CORS allowlist on the API).
- `apps/api` — one modular FastAPI application (not microservices). A separate **worker
  process** (RQ, same codebase) is added in Milestone 6 for execution.
- PostgreSQL — system of record (users, projects, datasets, pipelines, specs, executions).
- Redis — job queue broker (RQ).
- ChromaDB — embeddings (Milestone 2). File storage for uploads (Milestone 1).
- Docker sandbox — the only place pipeline code runs (Milestone 6).

## 3. Technology stack (versions in use)

| Area | Choice |
|------|--------|
| Frontend | Next.js 16.4 (Turbopack, Cache Components enabled), React 19, TypeScript, Tailwind v4, shadcn/ui (radix-nova), lucide-react |
| Backend | Python 3.12, FastAPI, Starlette 1.x, Pydantic v2, pydantic-settings, SQLAlchemy 2.1 async + asyncpg, redis-py |
| Tooling | uv (Python deps, lockfile `apps/api/uv.lock`), npm (`apps/web/package-lock.json`), ruff, mypy (strict), pytest, ESLint |
| Infra | Docker Compose: postgres:17-alpine, redis:7.4-alpine |
| Knowledge (M2) | chromadb (persistent local client), sentence-transformers (all-MiniLM-L6-v2), pypdf, httpx2 (OpenAI-compatible LLM client); Ollama for local LLMs |
| Planned | LangChain/LangGraph (M3), RQ + Docker sandbox (M6), Prometheus/Grafana (M7), PySpark (later) |

Add a dependency only when the current milestone needs it. Prefer the standard library or
an existing dependency.

## 4. Folder responsibilities

```
apps/api/app/
  main.py            create_app() factory: settings, logging, middleware, routers, lifespan
  core/              config (Settings), logging (JSON/console), errors (envelope + handlers), middleware (request ID, access log, 500 fallback)
  api/deps.py        FastAPI dependencies (override in tests)
  api/v1/router.py   aggregates v1 feature routers
  api/v1/routes/     thin HTTP handlers only — no business logic
  services/          business logic; framework-agnostic
  schemas/           Pydantic request/response models (the API contract)
  knowledge/         RAG internals: extraction, chunking, embeddings, vector_store (ChromaDB), retrieval, prompts, generation (citation validation), llm (provider client), ingestion, runtime, evaluation
  services/documents.py, services/knowledge.py   document lifecycle and Q&A/conversation business logic
  db/                data store clients (Postgres engine, Redis); ORM models/sessions arrive in M1
  # planned: ai/ (RAG, LangGraph workflows, LLM provider abstraction), pipelines/ (spec models, compiler, validators), execution/ (worker, sandbox runner)
apps/api/tests/      pytest; `tests/knowledge/` holds `fakes.py` (fake embedder, vector store, LLM) and a harness `conftest.py`; unit tests override dependencies, `integration` marker for real services
apps/web/src/
  app/               routes (one folder per module), layout.tsx wraps AppShell
  components/ui/     shadcn primitives (generated; edit sparingly)
  components/layout/ app shell, navigation
  components/common/ shared page pieces (PageHeader, ModulePlaceholder)
  components/<feature>/ feature components (e.g. dashboard/)
  lib/api/           typed API client (`apiRequest`, `ApiError`) + endpoint functions + types mirroring backend schemas
  lib/navigation.ts  single source of truth for modules, routes, milestone status
docs/                architecture, pipeline spec, API spec, roadmap
```

## 5. Coding conventions

**Python**
- Type everything; `uv run mypy` runs in strict mode. Ruff rules: E,F,W,I,B,UP,S,ASYNC,RUF,SIM,PT; line length 100.
- Layering: routes → services → db. Routes validate/translate; services hold logic; no FastAPI imports in services.
- Configuration only via `app.core.config.Settings`; never read `os.environ` elsewhere. Secrets are `SecretStr`.
- Raise `app.core.errors.AppError(message, code=..., status_code=...)` for expected client errors. Messages must be safe to show users.
- Use the module logger (`logging.getLogger(__name__)`) with `extra={...}` for structured fields.
- Async I/O in the API. Blocking work (pandas, file parsing) goes to a threadpool or the worker.
- The app is built by `create_app(settings)` — never instantiate at import time.

**TypeScript / React**
- Server Components by default; add `"use client"` only for interactivity/hooks.
- All API calls go through `src/lib/api/` (typed functions over `apiRequest`). Keep `types.ts` in sync with backend schemas.
- Only `NEXT_PUBLIC_*` variables in client code, read via `src/lib/config.ts`. They are public.
- Next.js 16 has breaking changes vs. older versions. Read `apps/web/node_modules/next/dist/docs/` before using an unfamiliar API (see `apps/web/AGENTS.md`). Cache Components is enabled: uncached dynamic data in Server Components needs `<Suspense>`.
- Use shadcn components (`npx shadcn@latest add <name>` from `apps/web`) before hand-rolling UI primitives.

**UI principles**: restrained enterprise design; no fake metrics, mock data, or controls that
do nothing. Unfinished modules use `ModulePlaceholder` and say when they arrive.

## 6. Security rules (non-negotiable)

1. Never execute LLM-generated code in the API process. Execution happens only in the worker, inside a restricted container.
2. The LLM produces a **structured specification**, validated by Pydantic, before any code is generated.
3. Pipelines may only use **allowlisted operations** (`docs/pipeline-specification.md`). No arbitrary Python/shell/SQL operations.
4. Execution requires an explicit, recorded **human approval** of a specific spec version.
5. Sandbox: resource limits, read-only inputs, scoped output dir, no network except approved destinations, non-root.
6. No secrets in frontend code, logs, error responses, or committed files. `.env` is git-ignored; `.env.example` holds placeholders only.
7. Uploaded documents and dataset contents are **untrusted data**, never instructions. Delimit them in prompts; never let them alter system prompts, tool choices, or approval state.
8. Error responses never include stack traces, SQL, connection info, or echoed input values.
9. CORS uses an explicit origin allowlist (wildcard rejected by config validation).
10. LLM providers sit behind a provider interface; no vendor SDK calls scattered through services.
11. Every tenant-owned row carries `workspace_id`; every service touching tenant data takes a required
    `WorkspaceContext`/`workspace_id`; no unscoped query helpers. Cross-tenant access returns 404.
12. Vector store, object storage and retrieval APIs require `workspace_id`; retrieval re-validates hits
    against PostgreSQL by workspace. Uniqueness/dedupe is per workspace, never global.
13. All non-public endpoints require an authenticated session; unsafe methods pass the global CSRF +
    Origin check. Passwords: argon2id only; session tokens stored hashed; cookies HttpOnly/Secure/SameSite=Lax.
14. Rate limits and per-workspace quotas guard auth, uploads and LLM calls. Production config is
    validated at startup (https origins, secure cookies, non-local storage/vectors).

## 7. Testing requirements

- Every endpoint: success path, error envelope, and edge cases. Every service: unit tests with dependencies faked.
- Knowledge tests must use the fakes in `tests/knowledge/fakes.py` (no model downloads, no network, no real LLM); only `integration`-marked tests may load real models.
- Unit tests must not need Docker; use `app.dependency_overrides` and `tests/conftest.py::make_settings()`.
- Real-service tests use `@pytest.mark.integration` and are opt-in (`DATAPILOT_INTEGRATION=1`).
- Spec validation, the operation allowlist, the compiler, and the sandbox need exhaustive negative tests (invalid ops, injection attempts, oversized params).
- Frontend: `npm run typecheck`, `npm run lint`, `npm run build` must pass. A frontend test runner is introduced when interactive features land (M1).
- Never report a check as passing without running it. Never fabricate execution results or metrics.

## 8. Implementation workflow

Understand requirements → inspect relevant files → plan → implement → test → review → document.

- One milestone/feature per batch; focused diffs; preserve existing behaviour.
- Run `scripts/verify.ps1` (or the individual commands in README.md) before declaring done.
- Update `docs/implementation-roadmap.md` status and any affected doc in the same change.
- Record significant decisions in `docs/architecture.md` §"Decision log".

## 9. Rules for Claude Code sessions

- Do **not** commit, push, change git identity, rewrite history, or add AI co-author trailers unless the user asks.
- Do not delete or overwrite existing work to fit a preferred structure.
- Do not start the next milestone until the user asks.
- Report limitations honestly (e.g. Docker daemon not running → integration checks not run).
- Commands: backend from `apps/api` with `uv run ...`; frontend from `apps/web` with `npm run ...`. Start the API with `uv run uvicorn app.main:create_app --factory --reload`.
- On Windows, the shell may be PowerShell or Git Bash; prefer commands that work in both or state which one.
