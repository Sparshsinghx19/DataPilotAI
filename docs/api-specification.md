# DataPilot AI — API Specification

Status: health endpoints (M0), dataset endpoints (M1), document/knowledge endpoints (M2) and
authentication/workspaces (M2.5) are **implemented**; everything under "Future modules" is **planned** and may change. Interactive docs: `http://localhost:8000/docs` (disabled when
`APP_ENV=production`).

## 1. Conventions

| Topic | Convention |
|-------|------------|
| Base path | `/api/v1` — breaking changes go to `/api/v2` |
| Format | JSON (`application/json`), UTF-8; multipart only for uploads |
| Naming | `snake_case` JSON fields; plural nouns for collections (`/datasets/{dataset_id}`) |
| IDs | UUIDs (from M1) |
| Timestamps | ISO 8601 with timezone, UTC |
| Success | Return the resource directly (no envelope) |
| Lists | `{"items": [...], "total": n, "limit": n, "offset": n}` (from M1) |
| Errors | Uniform error envelope (below) |
| Request IDs | `X-Request-ID` on every response; a valid caller-supplied value (`[A-Za-z0-9._-]{1,128}`) is reused, otherwise generated |
| Long-running work | `202 Accepted` + job resource to poll (planning, generation, execution) |
| CORS | Origins from `CORS_ORIGINS` (explicit allowlist), **credentials allowed**; methods GET/POST/PUT/PATCH/DELETE/OPTIONS; headers `Content-Type`, `X-Request-ID`, `X-DataPilot-Client`, `X-Workspace-Id` |
| Auth | Opaque session cookie (`dp_session` in development, `__Host-dp_session` when Secure). Every endpoint except `health/*`, `auth/register`, `auth/login`, `auth/logout` requires it; otherwise `401 unauthenticated`. Browsers send it with `credentials: "include"` |
| Workspace | Optional `X-Workspace-Id: <uuid>` selects the active workspace (default: the personal one). Membership is checked server-side; a non-member or malformed id gets `404 workspace_not_found`. Writes need role owner/admin/member (`403 forbidden` for viewers) |
| Tenancy | Every resource belongs to one workspace. Another workspace's resource is reported as **404** (never 403), including by known UUID; lists and counts include only the active workspace. Conversations are private to their creator |
| CSRF guard | **Every** `POST`/`PUT`/`PATCH`/`DELETE` requires `X-DataPilot-Client: web` (`403 client_header_required`), and a present `Origin` must be allowlisted (`403 origin_not_allowed`). Global ASGI middleware, runs before the body is parsed |
| Rate limits | Per user, Redis fixed windows: all authenticated APIs (300/min), uploads (30/h, documents + datasets), AI questions (30/min), re-index (20/h); login/register per IP/email. Over the limit: `429 rate_limited` + `Retry-After` (message states the seconds). Redis down: `503 rate_limiter_unavailable` for auth, uploads, AI, re-index and every write; authenticated reads continue and the degradation is logged |
| Quotas | Per workspace (configurable): datasets, documents, stored bytes, indexed chunks, AI requests/day, AI tokens/month (UTC). Exceeded: `403 quota_exceeded` with `details[0].field` in `datasets_count`, `documents_count`, `storage_bytes`, `ai_requests`, `ai_tokens`. Concurrency: `429 too_many_concurrent_operations` + `Retry-After` (documents processing, AI calls in flight). A document whose chunks would exceed the chunk quota ends `failed` / `chunk_quota_exceeded` |

## 2. Error envelope

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request is invalid.",
    "request_id": "5f0c2a9d0e6b4c1f9a1b2c3d4e5f6a7b",
    "details": [
      { "field": "query.limit", "message": "Input should be less than or equal to 100", "type": "less_than_equal" }
    ]
  }
}
```

| Situation | Status | `code` |
|-----------|--------|--------|
| Request validation failure | 422 | `validation_error` (input values are never echoed) |
| Unknown route | 404 | `not_found` |
| Wrong method | 405 | `method_not_allowed` |
| Other `HTTPException` | its status | snake_case HTTP phrase (e.g. `forbidden`) |
| Business rule (`AppError`) | chosen status | chosen code (e.g. `dataset_locked`) |
| Missing `X-DataPilot-Client` header (documents, knowledge writes) | 403 | `client_header_required` |
| Upload or body over the size limit | 413 | `file_too_large` |
| Database unreachable | 503 | `database_unavailable` |
| Unhandled exception | 500 | `internal_error`, generic message; details only in server logs |

## 3. Health endpoints [Implemented]

### `GET /api/v1/health/live`

Process is up. Never touches dependencies.

`200 OK`
```json
{ "status": "ok", "service": "DataPilot AI API", "version": "0.1.0" }
```

### `GET /api/v1/health/ready`

PostgreSQL (`SELECT 1`) and Redis (`PING`) checked concurrently, each bounded by
`HEALTH_CHECK_TIMEOUT_SECONDS`.

`200 OK` when every check passes, `503 Service Unavailable` otherwise — same body shape:
```json
{
  "status": "not_ready",
  "checks": {
    "database": { "status": "ok", "latency_ms": 3.12, "error": null },
    "redis": { "status": "error", "latency_ms": 2000.4, "error": "timeout" }
  }
}
```
`error` is `null`, `"timeout"`, or `"unavailable"`. Underlying exception details are logged
server-side only.

## 3a. Authentication and account [Implemented M2.5]

`SessionResponse`: `user` (`id`, `email`, `display_name`, `created_at`), `workspaces[]` (`id`,
`name`, `slug`, `role`, `is_personal`), `default_workspace_id`. Responses that set or return a
session carry `Cache-Control: no-store`. Passwords: 12-128 characters, not a common password,
not the email; stored only as argon2id hashes.

| Method and path | Request | Success | Errors |
|-----------------|---------|---------|--------|
| `POST /auth/register` | `{email, password, display_name?}` | `201` `SessionResponse` + session cookie; creates a personal workspace (role owner) | 409 `email_taken`; 422 `invalid_email`, `weak_password`, `validation_error`; 429 (5/h per IP); 503 |
| `POST /auth/login` | `{email, password}` | `200` `SessionResponse` + new session cookie (any presented session is revoked) | 401 `invalid_credentials` (same message for unknown email, wrong password, disabled user; constant-work hashing); 429 (10/15 min per IP, 5/15 min per email); 503 |
| `POST /auth/logout` | | `204`, session revoked server-side, cookie cleared (no-op without a session) | 403 (CSRF) |
| `POST /auth/logout-all` | | `204`, every session of the user revoked | 401 |
| `GET /auth/me` | | `200` `SessionResponse` | 401 |
| `PATCH /auth/me` | `{display_name}` | `200` `SessionResponse` | 401; 422 |
| `POST /auth/password` | `{current_password, new_password}` | `204`; all sessions revoked, a fresh cookie issued | 400 `invalid_current_password`; 401; 422 `weak_password`; 429 |

Sessions: 256-bit random token, only its SHA-256 stored (`auth_sessions`); 14-day idle and 30-day
absolute expiry; revoked, expired, idle or disabled-user sessions get 401.

## 3b. Workspace usage [Implemented M2.5C]

`GET /workspace/usage` (active workspace; any role) → `200` `WorkspaceUsageResponse`:
`storage_bytes`, `datasets`, `documents`, `indexed_chunks`, `ingestion_in_progress` (each
`{used, limit}`), `ai` (`requests_today`, `tokens_this_month`, `in_flight` meters;
`requests_this_month`; `requests_without_token_counts` — calls whose provider reported no
tokens, which are **not** estimated; `day_resets_at`, `month_resets_at`), upload size limits,
and `rate_limits[]` (`bucket`, `limit`, `window_seconds`). All values are measured from the
workspace's rows. Errors: 401; 404 `workspace_not_found`.

## 4. Documents [Implemented M2]

Model: `DocumentResponse` (`apps/api/app/schemas/knowledge.py`, mirrored in
`apps/web/src/lib/api/knowledge-types.ts`). Key fields: `id`, `name`, `original_filename`,
`content_type`, `file_extension`, `file_size_bytes`, `checksum_sha256`, `page_count`, `char_count`,
`status` (`DocumentStatus`), `error_code`, `error_stage`, `error_message` (client-safe text for
`error_code`), `chunk_count`, `embedding_model`, `indexed_at`, `created_at`, `updated_at`.
Storage keys, file paths and raw exception text are never returned. Writes marked (H) need the
`X-DataPilot-Client: web` header. All routes are workspace-scoped (M2.5): `409
document_duplicate` compares only within the active workspace, so an identical file in another
workspace uploads normally.

| Method and path | Request | Success | Errors |
|-----------------|---------|---------|--------|
| `POST /documents` (H) | multipart: `file` (PDF, `.md`/`.markdown`, `.txt`), optional `name` (max 255) | `202` `DocumentResponse` (indexing continues in the background; poll `GET /documents/{id}`) | 400 `unsupported_file_type`, `empty_file`, `file_type_mismatch`; 403; 409 `document_duplicate`; 413 `file_too_large`; 422; 503 |
| `GET /documents` | query: `limit` 1-100 (50), `offset` >= 0, `status` | `200` `DocumentListResponse` (`items`, `total`, `limit`, `offset`) | 422 |
| `GET /documents/{document_id}` | | `200` `DocumentResponse` | 404 `document_not_found` |
| `POST /documents/{document_id}/reindex` (H) | | `202` `DocumentResponse` (re-extract, re-chunk, re-embed; idempotent) | 403; 404; 409 `document_busy` (already processing); 503. A missing stored file surfaces later as `status: failed`, `error_code: file_missing` |
| `DELETE /documents/{document_id}` (H) | | `204` (removes chunks, vectors, stored file) | 403; 404; 503 `vector_store_unavailable` (document left `failed`; retry DELETE) |

Per-document failures after acceptance are recorded as `status: failed` with an `error_code` (for
example `pdf_encrypted`, `pdf_malformed`, `pdf_too_many_pages`, `document_empty`,
`text_decode_error`, `binary_content`, `document_too_large`, `extraction_timeout`,
`embedding_model_unavailable`, `embedding_failed`, `vector_store_unavailable`,
`embedding_model_mismatch`, `processing_interrupted`). The full list is `DOCUMENT_ERROR_MESSAGES`.

## 5. Knowledge [Implemented M2]

All routes are under `/knowledge`. (H) = requires `X-DataPilot-Client: web`.

| Method and path | Request | Success | Errors |
|-----------------|---------|---------|--------|
| `POST /knowledge/query` (H) | `KnowledgeQueryRequest`: `question` (1-10000, trimmed; also limited by `RAG_QUESTION_MAX_CHARS`), optional `conversation_id`, `document_ids` (max 50), `top_k` 1-10. Unknown fields rejected | `200` `KnowledgeAnswerResponse` | 403; 404 `conversation_not_found`; 422 `validation_error`, `invalid_question`, `question_too_long`; 502 `llm_auth_failed`, `llm_invalid_response`; 503 `llm_not_configured`, `llm_unavailable`, `llm_rate_limited`, `embedding_model_unavailable`, `embedding_failed`, `vector_store_unavailable`, `database_unavailable`; 504 `llm_timeout` |
| `GET /knowledge/status` | | `200` `KnowledgeStatusResponse`: `embedding`, `vector_store`, `llm` (each `status`: `ok`, `not_loaded`, `not_configured`, `unavailable`, `error`), `documents` counts, `limits` | 503 `database_unavailable` |
| `POST /knowledge/conversations` (H) | optional `{ "title": str (max 200) }` | `201` `ConversationResponse` | 403 |
| `GET /knowledge/conversations` | `limit` 1-100 (50), `offset` | `200` `ConversationListResponse` | 422 |
| `GET /knowledge/conversations/{id}` | | `200` `ConversationResponse` | 404 `conversation_not_found` |
| `GET /knowledge/conversations/{id}/messages` | `limit` 1-200 (100), `offset` | `200` `MessageListResponse` (oldest first, with citations) | 404 |
| `DELETE /knowledge/conversations/{id}` (H) | | `204` | 403; 404 |

`KnowledgeAnswerResponse`: `status` (`answered` or `insufficient_context`), `answer`, `citations`
(sources cited in the answer), `sources` (all sources given to the model), `unknown_citations_removed`,
`conversation_id`, `user_message_id`, `assistant_message_id`, `model`, `usage` (`prompt_tokens`,
`completion_tokens`), `timings` (`retrieval_ms`, `generation_ms`). A `CitationResponse` carries
`source_id` (`S1`...), `document_id`, `document_name`, `original_filename`, `chunk_id`,
`chunk_index`, `page_number`, `section`, `excerpt`, `similarity`; it is resolved from server-side
metadata, never from model output. Behaviour: [rag-architecture.md](rag-architecture.md).

Other knowledge error codes (mapped in `app/api/knowledge_errors.py`): 400 `invalid_storage_key`;
409 `embedding_model_mismatch`; 500 `storage_io_error`; 503 `vector_store_error`. `llm_*` codes
are listed in the table above.

## 6. Future modules [Planned]

| Module | Milestone | Indicative endpoints |
|--------|-----------|----------------------|
| Pipelines | M3–M5 | `POST /pipelines` (requirement), `GET /pipelines/{id}`, `GET /pipelines/{id}/versions/{v}`, `PUT /pipelines/{id}/spec` (new version), `POST /pipelines/{id}/versions/{v}/generate`, `POST /pipelines/{id}/versions/{v}/validate` |
| Execution | M6 | `POST /pipelines/{id}/versions/{v}/approve`, `POST /pipelines/{id}/versions/{v}/executions`, `GET /executions/{id}`, `GET /executions/{id}/logs` |
| Monitoring | M7 | `GET /metrics` (Prometheus, internal), `GET /monitoring/executions/summary`, `GET /monitoring/datasets/{id}/drift` |
