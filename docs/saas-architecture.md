# DataPilot AI — Production SaaS Architecture

Status: **M2.5 implemented 2026-11-27** — A/B (authentication, workspaces, isolation) and C
(rate limits, quotas, AI metering, object storage); see §12-§13. P1 remains before public
launch.
Inputs: [architecture.md](architecture.md), [pipeline-specification.md](pipeline-specification.md),
[audits/m0-m2-final-audit.md](audits/m0-m2-final-audit.md), and the current source code.

**Product change.** DataPilot AI becomes a publicly accessible, multi-user SaaS application.
Every resource belongs to a workspace. The server enforces authentication and authorization on
every request. One tenant must never be able to observe another tenant's data, including data
that could leak through retrieval, citations, error responses, or timing and existence oracles.

Approach: extend the current stack (FastAPI, PostgreSQL, Redis, Next.js, provider interfaces).
Replace a component only where a production requirement is demonstrated (§5, §6).

---

## 1. Assessment of the current implementation

| # | Area | Current state (verified in code) | Production gap | Severity |
|---|------|----------------------------------|----------------|----------|
| 1 | AuthN/AuthZ | None. `api/deps.py` already injects session, settings and runtime per request, so a principal dependency fits there. | Every route is anonymous. | Blocker |
| 2 | Ownership | `datasets`, `knowledge_documents`, `document_chunks`, `knowledge_conversations` and `knowledge_messages` have no owner or workspace columns. | Needs migrations and a backfill. | Blocker |
| 3 | Cross-tenant leakage | Duplicate detection compares `checksum_sha256` **globally** (`services/documents.py:72`). Retrieval re-validates vector hits against PostgreSQL (`retrieval.py:168`), but only by chunk and document id. Conversation and document lists are unscoped. | A duplicate-upload 409 would reveal that another tenant holds the same file. Lists, gets, retrieval and citations would all cross tenants. | Blocker |
| 4 | ChromaDB | One persistent local collection. The process-level lock exists because local Chroma requires a **single writer** (`ingestion.py`). Metadata holds `document_id` and `chunk_id` only. | Cannot run multiple API replicas or separate workers safely. There is no tenant filter. | Blocker (filter); pre-launch (backend) |
| 5 | File storage | Local disk. `DocumentStorage` is a class. Datasets use a module-level `resolve_storage_path()` that returns a filesystem `Path` given to pandas. | No object-storage seam for datasets, and keys are not tenant-prefixed. | Pre-M3 (seam); pre-launch (S3) |
| 6 | LLM | `LLMProvider` Protocol plus an OpenAI-compatible client over `httpx2`. | Hosted OpenAI-compatible endpoints work through configuration only. Per-tenant quotas and usage metering are missing. | Pre-M3 (quota) |
| 7 | CSRF/CORS/sessions | CORS uses an explicit allowlist with `allow_credentials=False`. The CSRF guard (`X-DataPilot-Client`) is **opt-in per route**: `POST /datasets` has none. | Cookie sessions need credentialed CORS and a **global** guard on unsafe methods. | Blocker |
| 8 | Resource and DoS limits | Upload size caps exist (documents 25 MB, CSV 50 MB). Embedding and PDF parsing run in the API process under one lock. There are no rate limits or quotas. | One user can saturate ingestion for everyone or exhaust LLM spend. PDF parsing cannot be killed (audit). | Blocker (limits); pre-launch (worker) |
| 9 | Hosting | Compose runs Postgres and Redis only. There are no API or web images, CI, TLS or backups. | See §8. | Pre-launch |
| 10 | Local data | One development database with a few datasets and documents, plus a Chroma collection. | Backward-compatible migration needed (§4). | Pre-M3 |

---

## 2. Recommended production architecture

```
Browser ──HTTPS──> app.<domain>  (Next.js on Vercel)
   │  fetch(credentials:"include"), header X-DataPilot-Client
   └──HTTPS──> api.<domain>  (FastAPI containers, ≥2 replicas, stateless)
                  │  session cookie → Principal → WorkspaceContext
                  ├── PostgreSQL (managed, pgvector)  system of record + vectors
                  ├── Redis (managed)                 RQ queue, rate limits, quotas
                  ├── Object storage (S3/R2, private) uploads, extracted text, outputs
                  └── LLM provider (hosted, OpenAI-compatible)
              Worker containers (RQ, same codebase): ingestion, embeddings, PDF parsing
              Sandbox runners (M6): isolated VM-level execution, separate from workers
```

Technology decisions. Each row is recorded in the architecture.md decision log as D23–D29.

| Concern | Choice | Alternatives considered | Why |
|---------|--------|------------------------|-----|
| Authentication | **First-party auth in FastAPI**: email + password hashed with argon2id (`argon2-cffi`), opaque server-side sessions stored hashed in PostgreSQL, httpOnly cookie. Code sits behind an `auth` service seam so OIDC (Google, then enterprise SSO) can be added later. | Managed IdP (Clerk, Auth0, WorkOS, Supabase Auth): faster MFA/SSO, but per-MAU cost, vendor lock-in, JWT verification plus webhook user sync, and a second source of truth for users. Stateless JWT: no immediate revocation. | Keeps the API as the single enforcement point. Sessions can be revoked instantly. Adds one small dependency. Fits the existing test harness (`dependency_overrides`). Revisit when enterprise SSO is required. |
| Authorization | Workspace membership with roles (`owner`, `admin`, `member`, `viewer`), enforced in a FastAPI dependency and in services. PostgreSQL RLS is added as a second layer before launch. | Policy engine (OPA, Cerbos). | Four roles do not justify a policy engine. |
| Vectors (production) | **pgvector** in the existing PostgreSQL, implemented behind the current `VectorStore` Protocol. Chroma stays as the development/local option. | Chroma server mode; managed vector DB (Pinecone, Qdrant Cloud). | Demonstrated requirement: local Chroma allows a single writer only, which conflicts with multiple replicas plus workers. pgvector gives transactional consistency with chunk rows, tenant filtering in SQL and RLS, and one less service to run and pay for. Corpus sizes fit HNSW in Postgres. |
| Object storage | `ObjectStorage` Protocol with `LocalObjectStorage` (development) and `S3ObjectStorage` (S3, R2 or MinIO), private bucket, server-side proxying or short-lived presigned GET URLs. | — | S3 API is the portable standard. |
| Jobs | RQ on Redis (already planned for M6). Ingestion moves out of the API process into the worker. | Celery, Arq. | Already decided (D2). |
| LLM | Existing `OpenAICompatibleProvider` pointed at a hosted endpoint (OpenAI-compatible APIs, including vLLM/Ollama for self-hosting). Add a native adapter only if the chosen vendor requires one. | Vendor SDKs. | Already behind a Protocol (CLAUDE.md §6.10). |
| Embeddings | Keep `all-MiniLM-L6-v2` locally, in the **worker** only. A hosted `EmbeddingProvider` is optional. | Hosted embeddings API. | Free and deterministic. Must run on worker CPU, not in the API. A model change re-indexes through `ensure_compatible`. |
| Hosting | Web on Vercel. API and worker as containers on a container PaaS (Fly.io, Render or Railway). Managed PostgreSQL with pgvector (Neon, Supabase or RDS). Managed Redis (Upstash or Redis Cloud). Cloudflare R2 or S3 for storage. | AWS ECS Fargate + RDS + ElastiCache + S3 (more operations work; choose it when compliance requires); a single VM with Compose (cheap, but patching, TLS and backups become your job). | Lowest operational burden at launch. Every component is portable to AWS later. |
| Observability | JSON logs (already built) shipped to the platform log drain; Sentry for errors (API and web); OpenTelemetry traces later (M7). | — | Small footprint. |

---

## 3. Authentication, sessions and authorization

**Data model (migration 0003).**
- `users(id, email citext unique, password_hash, email_verified_at, created_at, disabled_at)`
- `workspaces(id, name, slug unique, created_at)`
- `workspace_members(workspace_id, user_id, role, created_at, PK(workspace_id, user_id))`
- `auth_sessions(id, user_id, token_hash unique, created_at, last_seen_at, expires_at, revoked_at, ip_hash, user_agent)`
- `email_tokens(id, user_id, purpose, token_hash, expires_at, used_at)`. Created in M2.5; the email flows that use it are P1.

**Sessions.**
- Generate a 256-bit random token. Store only its SHA-256 hash.
- Cookie: `__Host-dp_session`, `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, host-only on `api.<domain>`.
- Expiry: 14 days idle, 30 days absolute. Rotate the token on login and on privilege change.
- Logout revokes the server row. "Sign out everywhere" revokes all of the user's sessions.
- Development runs on `http://localhost` with `Secure` relaxed only when `APP_ENV=development`.

**Credentials.**
- Hash passwords with argon2id (library defaults).
- Passwords must be 12–128 characters and are checked against a small common-password list.
- Login returns a generic error message.
- Verify a constant dummy hash when the email is unknown, so response timing does not reveal account existence.

**CSRF.**
- `SameSite=Lax` cookie.
- A **global** middleware rejects unsafe methods (POST, PUT, PATCH, DELETE) that lack `X-DataPilot-Client`. This extends the existing guard; it is no longer opt-in per route.
- The same middleware checks that `Origin` is in `CORS_ORIGINS`.
- A custom header forces a CORS preflight, so other origins cannot send it.

**CORS.** Credentialed requests are allowed only from the explicit allowlist (`allow_credentials=True`). The existing wildcard rejection stays.

**Principal resolution.**
- `get_principal` dependency: read the cookie, look up the session (cached in Redis for up to 60 s and invalidated on revoke), and return `Principal(user_id, session_id)`. No valid session returns 401 `unauthenticated`.
- `get_workspace` dependency: read `X-Workspace-Id` (the frontend sends the active workspace), require membership, and return `WorkspaceContext(workspace_id, user_id, role)`. If the header is absent, use the user's personal workspace.
- Role checks: `require_role("member")` for writes and `"viewer"` for reads. Future pipeline approval requires `admin` (CLAUDE.md §6.4: approvals are recorded with `approved_by_user_id`).

**Service contract.**
- Every service function that touches tenant data takes `ctx: WorkspaceContext` (or `workspace_id`) as a **required** argument.
- No unscoped query helpers exist for tenant tables.
- A resource that belongs to another workspace returns **404**, never 403, so ids cannot be enumerated.

**Public endpoints.** Only these: `health/live`, `health/ready` (minimal body in production), `auth/register`, `auth/login`, and (P1) `auth/verify-email` and `auth/password-reset/*`.

**Registration** creates a user, a personal workspace and an `owner` membership in one transaction. Invites and multi-member UI are P2. The schema already supports them.

---

## 4. Workspace isolation and database migration

**Rules.**
- Every tenant-owned table gets `workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE` and, where meaningful, `created_by_user_id REFERENCES users ON DELETE SET NULL`.
- `workspace_id` is **denormalized onto child rows** (`document_chunks`, `knowledge_messages`) so retrieval and RLS never need a join to decide ownership.
- Composite foreign keys keep children in the same workspace as their parent: `(workspace_id, document_id) → knowledge_documents(workspace_id, id)`, backed by a unique constraint on `(workspace_id, id)`.

| Table | Ownership | Visibility |
|-------|-----------|------------|
| datasets | workspace | workspace members |
| knowledge_documents | workspace | workspace members |
| document_chunks | workspace (denormalized) | through document only |
| knowledge_conversations | workspace + `created_by_user_id` | **creator only** (private chats); admins cannot read them |
| knowledge_messages | workspace (denormalized) | through conversation |
| future pipelines, spec versions, approvals, executions | workspace | members; approval needs admin |

**Uniqueness becomes per workspace.** Use `UNIQUE (workspace_id, checksum_sha256)` for documents (and datasets, if dedupe is added). This removes the global duplicate oracle.

**Indexes.** Add `(workspace_id, created_at DESC)` on every list table and `(workspace_id, status)` on documents.

**Citations** are stored as snapshots in `knowledge_messages.citations`. Because they live inside a workspace-scoped, creator-private conversation, they never cross tenants. A citation to a deleted document still renders its stored excerpt. That is acceptable within the same workspace and documented for users.

**Migration plan (backward compatible, no data loss).**
1. `0003_identity`: create the identity tables. Add **nullable** `workspace_id` and `created_by_user_id` to the existing tables. No behaviour change.
2. Backfill command `uv run python -m app.cli bootstrap-owner --email <e>`. It prompts for a password and is never run automatically. It creates a user plus a "Default" workspace and assigns all existing rows to it in one transaction. It is idempotent.
3. `0004_enforce_tenancy`: refuses to run if any row has a null `workspace_id` (clear error). Then it sets `NOT NULL`, adds the foreign keys, composite foreign keys, indexes and per-workspace unique constraints, and drops the global checksum logic.
4. Vectors: run `reindex-all` (an existing capability, applied to every document) to rewrite vector metadata with `workspace_id`. Chunks are canonical in PostgreSQL, so this is lossless.
5. Files: existing storage keys stay valid (they are relative keys). New keys use `ws/{workspace_id}/{kind}/{uuid}{ext}`. No files are moved.

Downgrade paths drop only the added constraints and columns. Data stays in place.

**RLS (P1, before launch).**
- Policies `USING (workspace_id = current_setting('app.workspace_id')::uuid)` on every tenant table.
- The session dependency runs `SET LOCAL app.workspace_id` in each transaction.
- The app connects as a non-owner role. Migrations run as the owner role.
- This is defence in depth: application filters remain mandatory.

---

## 5. Vector isolation

- The `VectorRecord` and `VectorStore` Protocol change so that `upsert`, `query`, `delete_document` and `count_document` all take a **required** `workspace_id`. Implementations must apply it. There is no default and no unscoped query method.
- Chroma (development): metadata gains `workspace_id`; queries use `where={"$and": [{"workspace_id": ws}, <document filter>]}`. One shared collection is fine for development.
- pgvector (production, P1):
  - Table `chunk_embeddings(chunk_id PK FK, workspace_id, document_id, embedding vector(384))` with an HNSW cosine index.
  - Query: `WHERE workspace_id = :ws [AND document_id = ANY(:ids)] ORDER BY embedding <=> :q LIMIT :k`.
  - Because the store is the same database, the separate consistency verification step disappears.
  - Filtered HNSW recall is acceptable at expected per-tenant sizes. Revisit with partial indexes or `ef_search` tuning if recall drops.
- Retrieval re-validation (`retrieval.py:168`) also filters `KnowledgeDocument.workspace_id == ctx.workspace_id`. A hit can surface only if **both** the vector store and PostgreSQL agree on the workspace.
- Deletion is scoped by workspace and document. Workspace deletion cascades in PostgreSQL; with Chroma, a job also deletes the workspace's vectors.

---

## 6. Storage abstraction

```python
class ObjectStorage(Protocol):
    async def put_stream(self, key: str, chunks: AsyncIterator[bytes], *, max_bytes: int, content_type: str) -> StoredObject  # size + sha256
    async def open_local(self, key: str) -> AsyncContextManager[Path]   # local: real path; S3: temp download, deleted on exit
    async def delete(self, key: str) -> None
    async def exists(self, key: str) -> bool
```

- `DocumentStorage` and the dataset service (`resolve_storage_path`) both move onto this interface. pandas and pypdf keep reading local paths through `open_local`.
- `ingest_dataset` stops taking `fastapi.UploadFile` and takes an async byte iterator instead. This also fixes audit deviation 1.
- Keys are always generated by the server (`ws/{workspace_id}/...`). Client filenames are display-only, as they are today.
- Production uses a private bucket with server-side encryption and blocked public access. Downloads, if added, use presigned URLs valid for 5 minutes or fewer, issued only after an authorization check.
- Malware scanning is not in scope. Uploaded files are never served inline as HTML (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`).

---

## 7. Abuse prevention, limits and quotas

Rate limits use a Redis fixed-window counter in a FastAPI dependency, with no new dependency. When Redis is unavailable, auth endpoints **fail closed** and read endpoints fail open, with a log entry.

| Limit | Default (configurable) |
|-------|------------------------|
| Login | 10 per 15 min per IP; 5 per 15 min per email |
| Register | 5 per hour per IP |
| Authenticated API | 300 per minute per user |
| Knowledge queries | 30 per minute per user; 500 per day per workspace |
| Uploads | 20 per hour per workspace; existing per-file caps |
| Storage quota | 1 GB per workspace; 200 documents; 100 datasets |
| LLM tokens | monthly per-workspace cap, from `ChatResult.usage` recorded in `usage_events` |

- Responses over a limit are `429 rate_limited` with `Retry-After`. Quota breaches are `403 quota_exceeded`. Both use the existing error envelope.
- Ingestion (P1) runs in the worker with per-job timeouts and memory limits. PDF parsing runs in a subprocess that can be killed, which closes the audit item. The queue is fair per workspace (at most N concurrent jobs per workspace).
- Request body caps are enforced before parsing (the existing ASGI body-limit middleware).

---

## 8. Environments, secrets and deployment

- Environments: `development` (local Compose, Ollama, Chroma, local disk), `test` (fakes, SQLite/unit; Postgres for integration), `production`.
- `Settings` gains a production validator that refuses to start when:
  - any origin in `CORS_ORIGINS` is not https
  - cookies are not `Secure`
  - the vector backend is `chroma`
  - storage is `local`
  - `LLM_BASE_URL` is unset
  - `LOG_FORMAT` is not json
  - `/docs` is enabled
- Secrets come from the platform secret store as environment variables. They are never in images or the repository. Each environment has its own database, Redis, bucket and LLM key, and its own credentials. Production data is never used in development.
- Images: multi-stage builds, non-root user, pinned base images. Migrations run as a separate **release step** (`alembic upgrade head`), never at application start.
- Edge: TLS everywhere; HSTS; CSP on the web app; `X-Frame-Options: DENY`; `Referrer-Policy: strict-origin-when-cross-origin`.
- Backups: managed PostgreSQL point-in-time recovery (at least 7 days) and bucket versioning. Run a restore drill before launch.
- CI: run `scripts/verify.ps1` equivalents, the integration suite against service containers, and a dependency audit (`uv` and `npm audit`). Deploys run only from `main`.
- M6 sandbox: generated code never runs on API or worker hosts. It runs in per-execution VM-isolated runners (Fly Machines/Firecracker or ECS tasks) with no network except approved destinations (CLAUDE.md §6.1, §6.5). This is designed in M6, but the worker/runner split is reserved now.

---

## 9. Cost and scaling (estimates only; check current provider pricing)

| Component | Launch size | Rough monthly |
|-----------|-------------|---------------|
| Web (Vercel) | Hobby/Pro | $0–20 |
| API | 2 × 0.5–1 vCPU, 1 GB | $15–50 |
| Worker (embeddings, PDF) | 1 × 2 vCPU, 2–4 GB | $20–60 |
| PostgreSQL + pgvector | 1–2 vCPU, 2–4 GB, PITR | $20–70 |
| Redis | small managed | $0–15 |
| Object storage (R2) | < 50 GB | $1–5 |
| Errors and logs (Sentry free tier, platform logs) | — | $0–30 |
| **Infrastructure subtotal** | | **≈ $60–250** |
| LLM inference | per token, bounded by quotas | variable; the quota table caps it |

Scaling path: API replicas are stateless (add instances). Workers scale with queue depth. PostgreSQL scales vertically, then with read replicas. Revisit pgvector versus a dedicated vector database only past roughly 10M vectors or when measured p95 retrieval exceeds 200 ms.

---

## 10. Security boundaries

1. Browser → API: only cookie-authenticated, CSRF-guarded, CORS-allowlisted requests. The browser is untrusted; it never sends a `workspace_id` that the server trusts without a membership check.
2. API → data stores: every tenant query is scoped by `WorkspaceContext`; RLS is the second layer (P1). The application database role cannot run DDL.
3. API/worker → LLM: document content is untrusted data, delimited in prompts (existing). Prompts carry only the requesting workspace's chunks. Prompts and documents are not logged.
4. Worker → sandbox (M6): approved spec versions only; isolated VM; no credentials mounted.
5. Logs and errors: no secrets, tokens, passwords, emails in plain text (hash or mask), stack traces or SQL (existing envelope rules).

---

## 11. M2.5 — SaaS Foundation: plan and acceptance

### P0: mandatory before M3 (ordered)

1. **Settings and environments.** Production validator, session and cookie settings, rate-limit and quota settings. `.env.example` updated.
2. **Identity schema.** Migration `0003`, `bootstrap-owner` CLI, migration `0004`, per-workspace uniqueness, composite foreign keys, indexes.
3. **Auth API.** `POST /auth/register`, `/auth/login`, `/auth/logout`, `GET /auth/me`, `POST /auth/logout-all`. argon2id, hashed opaque sessions, cookie, generic errors, timing-safe unknown-email path.
4. **Global CSRF and Origin middleware** for unsafe methods; credentialed CORS. This closes the `POST /datasets` gap.
5. **Authorization dependencies** (`get_principal`, `get_workspace`, `require_role`). Every dataset, document, knowledge and conversation route and service is scoped. Cross-tenant access returns 404.
6. **Tenant-scoped vectors.** Required `workspace_id` in the `VectorStore` Protocol and in Chroma metadata and filters, retrieval re-validation by workspace, and a `reindex-all` CLI.
7. **Storage seam.** `ObjectStorage` Protocol plus `LocalObjectStorage`, workspace-prefixed keys, and a dataset service with no FastAPI dependency.
8. **Rate limits and quotas** (Redis), plus a `usage_events` table that records LLM token usage.
9. **Frontend.** Login and register pages, `credentials: "include"` in `apiRequest`, `X-Workspace-Id` header, 401 redirects to `/login`, user menu with logout. No mock data.
10. **Tests.**
    - Auth unit tests and a **cross-tenant negative matrix**: for every tenant endpoint, user B gets 404 or an empty result for A's resources (get, list, query, citations, delete, re-index, conversation messages, dataset preview).
    - Vector-filter tests with the fake store and with Chroma (integration).
    - CSRF, CORS and rate-limit tests.
    - Migration upgrade and backfill test on a database with existing rows.

### P1: before public launch (can run in parallel with M3)

Email verification and password reset (with an `EmailSender` interface: console in development, a transactional provider in production) · PostgreSQL RLS · `PgVectorStore` · `S3ObjectStorage` · ingestion and embeddings moved to the RQ worker, with a killable PDF subprocess · Dockerfiles, CI, release-step migrations, security headers · Sentry · backups and restore drill · account deletion and data export · production deployment and smoke test.

### P2: later

Workspace invites and member management UI · OIDC (Google) and enterprise SSO · MFA (TOTP/WebAuthn) · billing and plans · audit log · OpenTelemetry and metrics export (M7 shipped in-app operational monitoring and alerts only, with no external telemetry).

M7 adds a third process, the scheduler (`python -m app.operations.scheduler`), which needs
PostgreSQL and Redis but no Docker socket. A deployment must run it, or schedules will not fire
and alerts will not be evaluated. See `docs/operations.md`.

### M2.5 acceptance criteria

- [ ] Unauthenticated requests to any non-public endpoint return 401 with the error envelope.
- [ ] Cross-tenant matrix passes: no endpoint returns, counts, cites, retrieves, deletes or re-indexes another workspace's resource. Responses are 404, not 403.
- [ ] Uploading a file that another workspace already holds succeeds. There is no cross-tenant 409.
- [ ] A vector query without `workspace_id` cannot be expressed: the Protocol requires it, mypy enforces it, and tests cover it.
- [ ] Unsafe requests without the CSRF header, or from a non-allowlisted `Origin`, return 403, including `POST /datasets`.
- [ ] Session cookie is `HttpOnly` and `SameSite=Lax`, and `Secure` outside development. Logout revokes the session server-side. Passwords are stored only as argon2id hashes.
- [ ] Rate limits return 429 with `Retry-After`. Quotas return 403 `quota_exceeded`. LLM usage is recorded per workspace.
- [ ] Existing local data survives `0003` → backfill → `0004` → `reindex-all`, and is visible only to the bootstrap owner.
- [ ] `Settings(app_env="production")` refuses insecure configuration.
- [ ] `scripts/verify.ps1` and the integration suite pass. The frontend login → upload → ask → cite → logout flow is verified in a browser.

---

## 12. Implementation status (M2.5A/B, 2026-11-27)

**Implemented as designed**: §3 data model (`users`, `workspaces`, `workspace_members`,
`auth_sessions`, `email_tokens`), sessions (256-bit token, SHA-256 at rest, 14 d idle / 30 d
absolute, rotation on login and password change, server-side revocation, logout-all), argon2id
with constant-work unknown-email path and generic login errors, global CSRF + Origin middleware,
credentialed CORS allowlist, `get_current_session` / `get_workspace` / writer-role dependencies,
404 for foreign resources, creator-private conversations, §4 columns/composite FKs/per-workspace
checksum uniqueness/indexes, §5 required `workspace_id` in the `VectorStore` Protocol with Chroma
filters and PostgreSQL re-validation by workspace, workspace-prefixed storage keys, auth rate
limits (Redis, fail closed), production settings validator.

**Deviations** (recorded as D30-D32 in architecture.md):
- Migrations: `0003` creates identity tables; `0004` backfills pre-tenancy rows into a fixed
  member-less *legacy* workspace and enforces `NOT NULL` in one step. `bootstrap-owner` became
  `uv run python -m app.cli grant-legacy --email <user> [--role owner]`, run after the owner
  registers normally; with role owner it also takes over creator-less legacy conversations.
- Email is stored lower-cased in `VARCHAR(320)` with a unique constraint (no `citext` extension).
- Sessions are not cached in Redis yet (D32). Route protection in the web app is client-side (D31).

**Operator steps for an existing installation**
1. Back up: `docker exec datapilot-postgres-1 pg_dump -U datapilot -d datapilot -Fc > backup.dump`.
2. `cd apps/api && uv run alembic upgrade head`.
3. Register the owner account in the web app, then `uv run python -m app.cli grant-legacy --email <owner>`.
4. Stop the API (local Chroma allows a single writer), run `uv run python -m app.cli reindex-all`,
   start the API again. Until then legacy documents return no retrieval hits (their vectors lack
   `workspace_id`).

**Not yet implemented** — P1 (before launch): email
verification and password reset (tables exist), RLS, pgvector, S3, worker ingestion, Dockerfiles/CI/TLS/security headers, backups, account deletion/export.

---

## 13. Implementation status (M2.5C, 2026-11-27)

**Rate limits** (Redis fixed windows, atomic `INCR`+`EXPIRE` pipeline, per user): every
authenticated request (300/min) in `get_current_session`; uploads 30/h (documents and datasets
share the bucket); AI questions 30/min; re-index 20/h; login/register unchanged. 429 carries
`Retry-After`. Outage policy (D35): auth, uploads, AI, re-index and all writes fail closed
(503); authenticated reads continue with a warning log per request. Client IPs (D37):
`TRUSTED_PROXIES` CIDRs; right-most untrusted `X-Forwarded-For` hop; `0.0.0.0/0` rejected.

**Quotas** (configurable, per workspace; D33). Measured from authoritative rows; admission under
a workspace row lock held until the new row commits:

| Resource | Check | Response |
|----------|-------|----------|
| Datasets / documents count | pre-check + locked re-check at insert | 403 `quota_exceeded` |
| Stored bytes | pre-check caps the upload stream at the remaining bytes; locked re-check | 403 `quota_exceeded` (`storage_bytes`) |
| Per-file size | streaming cap (`DATASET_MAX_BYTES`, `DOCUMENT_MAX_BYTES`) | 413 `file_too_large` |
| Indexed chunks | locked check at index time, after the document's old chunks are removed | document `failed` / `chunk_quota_exceeded`, nothing partial |
| Concurrent ingestion | locked check at upload and re-index | 429 `too_many_concurrent_operations` |
| AI requests/day, tokens/month, concurrent AI calls | locked reservation before the provider call | 403 `quota_exceeded` / 429 |

Deletion releases storage, counts and chunks immediately (no counters to repair). Failed
uploads leave nothing stored (spool file removed; stored object deleted if the database insert
fails). Known bound: the token quota reserves `LLM_MAX_TOKENS` per in-flight call; prompt tokens
are only known afterwards, so the month can exceed the cap by at most the prompt tokens of the
calls in flight (≤ `QUOTA_MAX_CONCURRENT_AI` prompts).

**AI metering** (D34): `llm_usage_events` rows (`workspace_id`, `user_id`, `operation`,
`provider`, `model`, `status` pending/succeeded/failed/abandoned, `error_code`, `prompt_tokens`,
`completion_tokens`, `token_source` reported/estimated/unavailable, `reserved_tokens`,
`duration_ms`, timestamps). Reuse in M3: wrap the provider with
`MeteredLLM(llm, UsageMeter(sessions, settings), ctx, operation="pipeline_planning")`.
`estimated` is reserved for future use and never counted as usage. No cost is computed.

**Storage** (D36): `STORAGE_BACKEND=local|s3`. S3 objects are private (no ACLs), SSE `AES256` by
default, optional key prefix; keys `ws/{workspace}/documents/<hex>/original.<ext>` and
`ws/{workspace}/datasets/<id>/<name>.csv`. Keys and bucket names never appear in responses or
error messages. Existing local files and legacy keys keep working.

**Production setup still required for S3**: a private bucket with public access blocked,
default encryption, versioning; a lifecycle rule that aborts incomplete multipart uploads (1
day) and, because the startup orphan sweep only runs on local storage, a periodic job (P1) or
manual check for objects without a database row; credentials scoped to
`s3:GetObject/PutObject/DeleteObject/ListBucket` on that bucket only.

**Not verified**: a real cloud bucket (no credentials in this environment). The adapter is
verified against moto: round trip, SSE, content type, private ACL, missing objects,
unavailable bucket, temp-file cleanup and the full document/dataset API flow.

---

## 14. Pipeline planning in the tenancy model (M3, 2026-11-28)

`pipelines` and `pipeline_versions` are tenant-owned (`workspace_id`, composite FK keeping each
version in its pipeline's workspace, creator columns). Every route resolves the active workspace;
foreign pipeline, dataset and document ids return 404; writes require owner/admin/member. Plans
read only the caller's dataset profile and retrieve only the caller's indexed documents; policy
citations are rebuilt from those retrieved chunks. Every model call (including corrections) is
reserved and metered through `MeteredLLM` with `operation="pipeline_planning"` and counts
against the AI rate limit and quotas. The P1 launch blockers in §12-§13 are unchanged.

---

## 15. Deployment modes and privacy-first planning (2026-11-28)

**Objective.** Private enterprise deployment is the ultimate product goal, alongside this public
SaaS edition, from one codebase (architecture D42):

| Mode | Data leaving the customer boundary | Status |
|------|------------------------------------|--------|
| 1. Cloud SaaS | Approved dataset and document uploads, stored per workspace (§4-§6) | Implemented (M1-M2.5) |
| 2. Privacy-first planning | Schemas, aggregate statistics and sanitized policy notes only; no records, no uploads | Implemented in M3 |
| 3. Self-hosted enterprise | Nothing: private storage, retrieval, LLM inference and execution | M9 (packaging, SSO, governance); the seams below already exist |

**Mode 2 controls (implemented).** A schema-only source (manual schema or `datapilot.schema.v1`
metadata file) is validated strictly: unknown fields rejected, aggregates only, min/max only for
numeric/date columns. It is tenant data like any other: it lives only in the caller's workspace
rows (`pipeline_versions.dataset_snapshot`, `workspace_id` scoped, cross-workspace 404), never in
object storage or the vector store. Schema-only pipelines cannot reference a dataset row
(`CHECK` constraint, migration `0007`) and `bound_dataset_id()` refuses them, so no preview,
compilation or execution path can read records for them. LLM context never includes records or
sample values for any source; the exact context and a disclosure are available before planning
(`POST /pipelines/context-preview`) and recorded per version (`planning.llm_context`). Policy
notes are sanitized, capped, fenced and cited as `P#`, separate from retrieved `S#` evidence.
Authentication, roles (viewers cannot plan), CSRF, AI rate limits, quotas and `MeteredLLM` apply
unchanged; validation and preview make no model call.

**Mode 3 seams (no new code needed now).** `LLM_BASE_URL` already targets any OpenAI-compatible
server (Ollama, vLLM, a private gateway); `STORAGE_BACKEND` local or any S3-compatible store
(MinIO); `VECTOR_BACKEND` behind the `VectorStore` Protocol (pgvector planned, P1); the M6 worker
runs in the customer's own container runtime. Production config validation (§8) must accept
private endpoints for self-hosted installs in M9 without weakening the SaaS checks.

**Disclosure obligation.** The UI shows the provider, model and endpoint scope (from
`GET /pipelines/planning-provider`) above *Generate*, before any inference, and the context
preview returns the exact first request. Each version records what was actually sent
(`planning.llm_context`, `prompt_sha256`, per-call block manifest covering revisions and
corrections). Operators must still publish a privacy notice naming their provider before public
launch; tracked with the P1 items.

**Not a confidentiality guarantee.** Schema-only mode keeps records and sample values out of the
prompt, but column names, descriptions, statistics, the requirement, policy notes and retrieved
excerpts are transmitted and may themselves be confidential. Credential detection (reject typed
text, redact retrieved excerpts) is pattern-based and best effort. Full confidentiality requires
a self-hosted or contractually bound provider (mode 3 / M9).
