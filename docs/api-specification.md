# DataPilot AI — API Specification

Status: health endpoints (M0), dataset endpoints (M1) and document/knowledge endpoints (M2) are
**implemented**; everything under "Future modules" is **planned** and may change. Interactive docs: `http://localhost:8000/docs` (disabled when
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
| CORS | Origins from `CORS_ORIGINS`; methods GET/POST/PUT/PATCH/DELETE/OPTIONS; headers `Authorization`, `Content-Type`, `X-Request-ID`, `X-DataPilot-Client` |
| Auth | None yet. Planned: bearer token / OIDC before multi-user deployment |
| CSRF guard | State-changing requests (`POST`/`PUT`/`PATCH`/`DELETE`) under `/documents` and `/knowledge` require `X-DataPilot-Client: web`; otherwise `403 client_header_required`. Enforced in ASGI middleware before the body is parsed |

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

## 4. Documents [Implemented M2]

Model: `DocumentResponse` (`apps/api/app/schemas/knowledge.py`, mirrored in
`apps/web/src/lib/api/knowledge-types.ts`). Key fields: `id`, `name`, `original_filename`,
`content_type`, `file_extension`, `file_size_bytes`, `checksum_sha256`, `page_count`, `char_count`,
`status` (`DocumentStatus`), `error_code`, `error_stage`, `error_message` (client-safe text for
`error_code`), `chunk_count`, `embedding_model`, `indexed_at`, `created_at`, `updated_at`.
Storage keys, file paths and raw exception text are never returned. Writes marked (H) need the
`X-DataPilot-Client: web` header.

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
