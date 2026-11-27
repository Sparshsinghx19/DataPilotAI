# DataPilot AI — Architecture

Status legend: **[Implemented]** exists in the code today; **[Planned]** is the agreed design
for a later milestone and may change. Milestone numbers refer to
[implementation-roadmap.md](implementation-roadmap.md).

> **Product target: public multi-tenant SaaS** (D23). Authentication, workspace isolation,
> tenant-scoped vectors, object storage, quotas and production deployment are specified in
> [saas-architecture.md](saas-architecture.md) and delivered in M2.5 before M3. Where this
> document describes single-user local behaviour, the SaaS design takes precedence.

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
| Pipeline planning workflow (LangGraph), spec models | [Planned] M3 |
| Code generation | [Planned] M4 |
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

## 3. Frontend ↔ backend communication

- Base URL: `NEXT_PUBLIC_API_BASE_URL` (public, build-time inlined). All calls via
  `src/lib/api/client.ts::apiRequest`, which applies a timeout, parses the error envelope,
  and throws a typed `ApiError` (`code`, `status`, `requestId`, `details`).
- API versioning by path prefix: `/api/v1`. Every response carries `X-Request-ID`
  (exposed via CORS) — show it in error UIs for support.
- CORS: explicit origins from `CORS_ORIGINS`; credentials disabled until auth exists.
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

## 4. AI workflow [M2 RAG implemented; M3–M5 planned]

Principles:
- Use LangGraph only where a workflow genuinely has multiple steps with state, branching,
  or retries (pipeline planning + validation-correction loop). Plain functions elsewhere.
- One `LLMProvider` interface (`generate`, `generate_structured(schema)`, `embed` optional);
  provider chosen by config. Calls are logged with latency/token counts, never with secrets.
- Structured output is validated against Pydantic models; invalid output triggers a bounded
  number of repair attempts, then a surfaced failure (never silent acceptance).
- Untrusted content (documents, dataset samples, user text) is passed as delimited data and
  never concatenated into system instructions.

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

## 7. Validation architecture [Planned M5]

Layered, each producing machine-readable findings (`severity`, `code`, `path`, `message`):

1. **Structural** — Pydantic `PipelineSpec` parse (types, required fields, enums).
2. **Allowlist** — every operation type is registered; parameters match its schema.
3. **Schema flow** — simulate column sets/types through each step; references to missing
   columns, incompatible casts, or type mismatches fail.
4. **Policy** — destinations are approved connections; no disallowed columns (e.g. PII
   rules); resource limits within bounds.
5. **Generated code** — syntax check (`ast.parse`, SQL parser), forbidden constructs scan,
   compiled output matches the spec hash.
6. **Data quality (dry run)** — optional run on a sample in the sandbox.

## 8. Execution worker architecture [Planned M6]

```mermaid
sequenceDiagram
    participant U as User
    participant A as API
    participant Q as Redis (RQ)
    participant W as Worker
    participant S as Sandbox container
    U->>A: POST approve (spec version)
    U->>A: POST execute
    A->>A: verify approval matches spec hash
    A->>Q: enqueue job(execution_id)
    W->>Q: dequeue
    W->>A: (DB) load approved spec
    W->>W: compile allowlisted ops → script
    W->>S: run (read-only input mount, scoped output, CPU/mem/time limits, no network*, non-root)
    S-->>W: exit code, stdout/stderr, metrics file
    W->>A: (DB) persist status, logs, metrics, outputs
```

\* Network only to an explicitly approved destination (e.g. the target PostgreSQL) when a
write step requires it.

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
