# DataPilot AI — API Specification

Status: health endpoints (M0), dataset endpoints (M1), document/knowledge endpoints (M2) and
authentication/workspaces (M2.5) and pipeline planning (M3) are **implemented**; everything under "Future modules" is **planned** and may change. Interactive docs: `http://localhost:8000/docs` (disabled when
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

## 5a. Pipelines [Implemented M3]

All routes are workspace-scoped (foreign ids → 404). `POST` routes need a writer role (viewers
→ 403), the CSRF header, and use the per-user AI rate-limit bucket; every model call is metered
and quota-checked (`403 quota_exceeded`, `429 too_many_concurrent_operations`). Planning is
synchronous: expect seconds to a few minutes on a local model.

| Method and path | Request | Success | Errors |
|-----------------|---------|---------|--------|
| `GET /pipelines/planning-provider` | Any workspace role | `200` `PlanningProviderResponse`: `configured`, `provider`, `model`, `endpoint` (`scope`: `local`/`private`/`external`/`none`; `host` only when external), `structured_output`, `max_inference_attempts`, `max_output_tokens` | 401 |
| `POST /pipelines/context-preview` | Same source fields as `PlanRequest`; `requirement` optional. Any workspace role; no inference, nothing stored | `200` `ContextPreviewResponse`: `source_kind`, `name`, `row_count`, normalised `columns[]`, `schema_fingerprint`, `dataset_context`, `disclosure` (provider, model, endpoint, fields sent per column, policy inputs, `also_sent`, `never_sent`, `caveat`). With `requirement`: `messages` (exact system + user messages of the first planning request), `prompt_sha256`, `policy_sources` | 404 `dataset_not_found`, `document_not_found`; 409 `document_not_indexed`; 422 `validation_error` (strict metadata validation; values never echoed), `policy_notes_too_long`, `unsupported_column_names`, `possible_credential` |
| `POST /pipelines/plan` | `PlanRequest`: exactly one of `dataset_id` or `schema_source` (manual schema / `datapilot.schema.v1` metadata, see pipeline-specification §3.9), `requirement` (≤ `PIPELINE_REQUIREMENT_MAX_CHARS`), optional `document_ids` (≤ 20, indexed, own workspace), `use_policies` (default true), `policy_notes` (≤ 5 sanitized `{title, text}`, cited as `P#`), optional `failure_policy` (spec 1.1 quality section: `failure_policy`, `rejection_threshold_percent` 0–100 with ≤ 2 decimals for warn/fail modes only, `rejected_rows_output`; omitted → `reject_and_continue`) | `201` `PlanResponse` (`pipeline`, `version`) — version `status` is `valid`, `invalid` (validation failed after bounded attempts; draft kept, no hash) or `clarification_required` | 404 `dataset_not_found`, `document_not_found`; 409 `document_not_indexed`; 422 `requirement_too_long`, `unsupported_column_names`, `policy_notes_too_long`, `validation_error` (both or neither source, invalid metadata); 429; 502/503/504 `llm_*`; 503 `llm_not_configured` |
| `GET /pipelines` | `limit` 1-100, `offset` | `200` `{items: PipelineSummary[], total, limit, offset}` (newest first) | 401 |
| `GET /pipelines/{id}` | | `200` `{pipeline, latest}` | 404 `pipeline_not_found` |
| `POST /pipelines/{id}/versions` | `ReviseRequest`: `base_version` (must equal the latest), `instruction` and/or `answers` (≤ 20 `{question_id, values[], custom?}` answering the base version's clarification questions; at least one of the two), optional `requirement`, `document_ids`, `use_policies`, `schema_source` (schema-only pipelines: replace the schema; omitted: the stored schema is reused), `policy_notes` (omitted: reuse the base version's notes) | `201` `PlanResponse` with version `base_version + 1`; changed/removed steps are flagged as `revision_changed_step`/`revision_removed_step` warnings | 404; 409 `version_conflict` (checked before inference and again under a row lock at write time), `dataset_unavailable`; 422 `source_kind_mismatch` (schema replacement on a dataset pipeline); same planning errors as above |
| `GET /pipelines/{id}/versions` | | `200` `{items: PipelineVersionResponse[], total}` (newest first) | 404 |
| `GET /pipelines/{id}/versions/{n}` | | `200` `PipelineVersionResponse` | 404 `version_not_found` |

Planning, revision and preview reject typed text that looks like a credential with
`422 possible_credential` (value not echoed). Versions carry `requires_review` (a revision
removed or weakened a policy-backed constraint of its baseline and kept it after one correction;
see pipeline-specification §3.8) and `planning.prompt_sha256`, `planning.calls[].messages[]`
(per-call manifest), `planning.mandatory_baseline_version`, `planning.redacted_credentials`.

**Statuses (M3.1).** `valid`, `invalid` (failed validation after bounded attempts; draft kept,
no hash), `clarification_required` (no plan; questions attached) and `unsupported` (the
requirement needs operations outside the allowlist; reasons in `planning.unsupported_reasons`,
no plan).

**Clarification.** `clarification_questions[]` are objects: `id`, `question`, `kind`
(`multi` | `single` | `text`), `options[]` (`value`, `label`, `description`), `suggested[]`
(preselected values), `allow_custom`, `reason`, `source` (`planner`: deterministic,
schema-aware, asked without any model call; `model`). Earlier versions stored plain strings;
they are returned as `text` questions. Answer by posting `answers` to
`POST /pipelines/{id}/versions` on the latest version (`409 not_awaiting_clarification` if it is
not waiting; `422 invalid_clarification_answer` for unknown ids/options or unanswered planner
questions; `422 possible_credential`). The new version stores `clarification_answers`; choices are
applied as code-built steps (`clarified_*` step ids; column selection last) and, when nothing else
needs the model, the plan is built without inference (`planning.deterministic = true`,
`metadata.generated_by = "user"`).

**Inference trace (M3.1).** `planning` adds `think`, `context_tokens`,
`estimated_prompt_tokens`, `stop_reason` (`repeated_identical_output` | `attempts_exhausted`),
`deterministic`, and per call `thinking_chars` and `finish_reason` (`length` = truncated, never
parsed). Planning returns `422 context_too_large` before inference when the schema and
requirement cannot fit the context window with the output budget.

`PipelineSummary` and `PipelineVersionResponse` carry `source_kind` (`dataset` | `schema`);
schema-only pipelines and versions always have `dataset_id: null` (database check constraint).

`PipelineVersionResponse`: `version`, `status`, `requirement`, `revision_instruction`,
`source_kind`, `dataset_snapshot` (kind, columns/types used; schema-only versions also keep the
normalised `source`), `schema_fingerprint`, `document_ids`, `policy_notes`, `spec` (the
validated PipelineSpec, the rejected draft for `invalid`, null for clarification), `spec_hash`
(SHA-256 of canonical JSON; valid only), `findings[]`, `policy_citations[]`,
`clarification_questions[]`, `planning` (graph nodes visited, `inference_calls`, per-call model,
tokens and latency, totals — `null` when the provider did not report tokens — `duration_ms`,
`policy_sources_sent[]` (id, origin, title, chars) and `llm_context` (the disclosure above)),
`created_by_user_id`, `created_at`. Versions are immutable.

## 5b. Compilation and artifacts [Implemented M4]

Deterministic compilation of a **valid** plan version into portable code (no model call, no
data access; see [compiler.md](compiler.md)). Workspace-scoped (foreign ids → 404). Reads work
for any workspace role; `POST`/`DELETE` need a writer role (viewers → 403) and the CSRF header;
`POST` uses the per-user upload rate-limit bucket (`429`).

| Method and path | Request | Success | Errors |
|-----------------|---------|---------|--------|
| `GET /pipelines/compiler` | | `200` capability matrix: `compiler_version`, `spec_versions`, `targets{pandas,sql,pyspark,yaml: label, language, runtime, verification}`, `operations{op: support}`, `destinations` | 401 |
| `GET /pipelines/{id}/versions/{n}/artifacts` | | `200` `VersionArtifactsResponse`: `compiler_version`, `requires_review`, `source_kind`, `targets[]` (`target`, `label`, `verification`, `supported`, `issues[]` {code, path, message}, `artifact_id` of the current-compiler artifact), `items[]` (`ArtifactSummary`, newest first, all compiler versions) | 404 `pipeline_not_found`, `version_not_found`; 409 `version_not_valid`, `spec_integrity_error` |
| `POST /pipelines/{id}/versions/{n}/artifacts` | `{target: "pandas" \| "sql" \| "pyspark" \| "yaml"}` | `201` `ArtifactDetail` (new) or `200` (existing artifact for this version, target and compiler version; same bytes) | 404; 409 `version_not_valid`, `spec_integrity_error`, `artifact_quota_exceeded`; 413 `artifact_too_large`; 422 `compile_unsupported` (`details[]`: `type` = issue code, `field` = spec path, actionable message), `validation_error` (unknown target); 429 |
| `GET /pipelines/{id}/artifacts/{artifact_id}` | | `200` `ArtifactDetail`: summary + `files[]` (`path`, `language`, `sha256`, `bytes`, `content`; generated code first, then `README.md`, `manifest.json`, `requirements.txt`, `spec.json`), `warnings[]`, `manifest` | 404 `artifact_not_found`; 409 `artifact_integrity_error` |
| `GET /pipelines/{id}/artifacts/{artifact_id}/package` | | `200 application/zip` (`Content-Disposition: attachment; filename="<name>-v<n>-<target>.zip"`, `Cache-Control: no-store`) | 404; 409 `review_required` (runnable package never released for review-required versions), `artifact_integrity_error` |
| `DELETE /pipelines/{id}/artifacts/{artifact_id}` | | `204`; row and stored package removed, quota freed; the plan version is kept and can be recompiled (identical bytes) | 404 `artifact_not_found`; 403 viewer |

`ArtifactSummary`: `id`, `pipeline_id`, `version`, `target`, `compiler_version`, `spec_hash`,
`status` (`compiled` \| `review_required`), `requires_review`, `package_sha256`, `package_bytes`,
`package_available` (false for review-required versions), `created_at`. Limits:
`ARTIFACT_MAX_PER_WORKSPACE` (200), `ARTIFACT_MAX_PACKAGE_BYTES` (2 MiB).

## 5c. Data intelligence [Implemented M4.1]

Deterministic dataset analysis and objective-aware recommendations (no model call; see
[intelligence.md](intelligence.md)). Workspace-scoped (foreign ids → 404); any workspace role can
read. Reports contain aggregates only, never record values.

| Method and path | Request | Success | Errors |
|-----------------|---------|---------|--------|
| `GET /datasets/{id}/intelligence` | query `objective` (`general_cleaning` \| `sales_analysis` \| `forecasting` \| `reporting` \| `ml_features` \| `custom`), `target_column` | `200` `IntelligenceResponse`: `objective`, `objective_source` (`explicit` \| `inferred` \| `default`), `target_column`, `recommendations[]`, `report` (findings with `basis`, `confidence`, `coverage`, `evidence`, `limitations`; `sampled`, `complete`, `incomplete[]`, `budget`, `resources`), `cached` | 404 `dataset_not_found`, `file_not_found`; 422 `analysis_read_error`; 503 `analysis_busy`, `storage_io_error` |
| `POST /pipelines/recommendations` | exactly one of `dataset_id` / `schema_source`; optional `requirement`, `objective`, `target_column` | `200` `IntelligenceResponse` (schema-only: `rows_analyzed` 0, bases `metadata`/`name_heuristic`) | as above; 422 `validation_error` |

Planning changes: `POST /pipelines/plan` accepts optional `objective` and `target_column`.
Objective-only requirements return `clarification_required` with `source: "intelligence"`
questions (`recommendation`, `fingerprint`, options with code-built `effect`). Answers: `409
stale_recommendation` (schema changed), `422 invalid_clarification_answer` (contradictory
answers), `422 conflicting_instructions` (a text removes and keeps a column). Versions record
`planning.intelligence`, `planning.decisions`, `planning.directives` and `planning.coverage`;
new findings `decision_enforced`, `rejected_recommendation_restored`,
`rejected_recommendation_removed` (warnings), `decision_not_represented`,
`decision_order_changed`, `rejected_decision_applied`, `nothing_accepted` (errors).

## 5d. Execution [Implemented M6]

See [execution.md](execution.md). All endpoints require a session and are workspace-scoped.
Unknown ids and another workspace's resources return 404 `not_found`. Unsafe methods pass CSRF and the Origin check. Viewers
may read but cannot approve, revoke, resolve, run, cancel or save. No endpoint calls a model.
Responses carry record values only in the output and rejected previews and downloads.

| Method and path | Request | Success | Errors |
|---|---|---|---|
| `GET /executions/capabilities` | — | `200` `{sandbox: {mode, isolation, available, reason, runner_image}, targets: {pandas, sql, pyspark, yaml: {compilation, synthetic_validation, runtime_verified, managed_execution, external_execution}}, limits}` | 401 |
| `POST /pipelines/{id}/versions/{v}/binding` | `{dataset_id}` | `200` `Binding`: `expected[]`, `actual[]`, `matched`, `missing`, `additional`, `order_matches`, `types[]` (`compatible` \| `runtime_check` \| `incompatible`), `findings[]`, `compatible`, `source_kind` | 404, 409 `version_not_valid` |
| `POST /pipelines/{id}/versions/{v}/review-resolutions` | `{fingerprint, note}` (note 3–1000 chars) | `201` resolution (`200` when already recorded) | 409 `validation_required` (no current report), `finding_not_resolvable` (blocking, policy or non-allowlisted finding); 404 `not_found` (unknown fingerprint); 403 |
| `GET /pipelines/{id}/versions/{v}/review-resolutions` | — | `200` list | 404 |
| `POST /pipelines/{id}/versions/{v}/approvals` | `{target, dataset_id, confirm: true}`; rate bucket `execute` | `201` `Approval` (all bindings, `state`, `invalid_reasons`, `expires_at`) | 409 `not_ready_for_approval`, `review_required`, `binding_incompatible`, `artifact_integrity_error`, `dataset_integrity_error`; 422 `managed_execution_unsupported`, `validation_error` (no `confirm`); 503 `execution_unavailable`; 429 |
| `GET /pipelines/{id}/versions/{v}/approvals` | — | `200` list, newest first | 404 |
| `GET /approvals/{id}` | — | `200` `Approval` (state re-evaluated: `valid` \| `invalid` \| `revoked` \| `expired`) | 404 |
| `POST /approvals/{id}/revoke` | `{reason}` (3–500 chars) | `200` `Approval` | 404, 403 |
| `POST /executions` | `{approval_id}`; optional header `Idempotency-Key` (8–128 chars of `[A-Za-z0-9._:-]`); rate bucket `execute` | `202` `Execution` (`queued`); `200` with the existing run for a repeated key | 409 `approval_invalid` (with reasons), `idempotency_conflict`; 403 `quota_exceeded` (concurrency); 503 `execution_queue_full`, `execution_unavailable`; 429 |
| `GET /executions?pipeline_id&offset&limit` | — | `200` page of `Execution` (newest first, `limit` ≤ 100, default 20) | 404 |
| `GET /executions/{id}` | — | `200` `Execution`: `status`, `terminal`, `attempts`, timings, `failure_code`, `failure_reason`, `metrics` (measured; `llm_calls` 0), `warnings`, `has_output`, `has_rejected`, `output_sha256`, `saved_dataset_id`, provenance ids | 404 |
| `POST /executions/{id}/cancel` | — | `200` `Execution` (`cancelled` when it was queued, `cancelling` while it runs) | 409 `execution_finished`, 404 |
| `GET /executions/{id}/logs` | `offset`, `limit` | `200` page of lifecycle events `{at, event, detail}` (no record values) | 404 |
| `GET /executions/{id}/output` | `offset`, `limit` (≤ 200) | `200` `{columns, rows, offset, limit, total}` | 404 `no_output`, 410 `outputs_expired` |
| `GET /executions/{id}/output/download` | — | `200` `text/csv` attachment (sha256 verified before serving) | 404, 410, 409 `output_integrity_error` |
| `GET /executions/{id}/rejected` | `offset`, `limit` (≤ 200), `reason`, `step` | `200` page of `{input_row, step_id, column, reason, category, record}` plus `reasons[]` facets and `failure_policy` | 404, 410 |
| `GET /executions/{id}/rejected/download` | — | `200` `text/csv` | 404, 410 |
| `POST /executions/{id}/save-dataset` | `{name?}` | `201` `{dataset_id, execution_id}`; `200` when already saved | 404 `no_output` (only successful runs publish output), 410 `outputs_expired`, 403 `quota_exceeded` and other dataset-upload errors |

Failure codes on runs: `approval_invalid`, `timeout`, `out_of_memory`, `sandbox_error`,
`failure_policy_triggered`, `input_rejected`, `review_required`, `pipeline_failed`,
`pipeline_crashed`, `output_too_large`, `output_missing`, `output_contract_violation`,
`storage_quota_exceeded`, `infrastructure_unavailable`, `internal_error`.

`DatasetResponse.source_execution_id` names the run whose output a dataset was saved from.
Validation issues (M5) now carry `fingerprint` and `resolvable`.

## 5e. Operations [Implemented M7]

The details are in `docs/operations.md`. All operations endpoints are workspace-scoped and return
404 across tenants. Reads need membership; writes need a writer role and pass the CSRF and Origin
check.

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/schedules/preview` | Upcoming occurrences for a timing; `beyond_approval` per occurrence |
| POST, GET | `/schedules` | Create from a valid approval (201); list (archived only when filtered) |
| GET, PATCH | `/schedules/{id}` | Detail with upcoming runs; edit name, timing or misfire policy (new revision) |
| POST | `/schedules/{id}/approval` | Attach a fresh matching approval (does not resume) |
| POST | `/schedules/{id}/state` | `pause`, `resume` (re-checks the approval; 409 if invalid), `disable`, `archive` |
| POST | `/schedules/{id}/run` | Run now: a manual occurrence with the same checks (202) |
| GET | `/schedules/{id}/occurrences` | Occurrence history |
| GET | `/alerts`, `/alerts/counts`, `/alerts/{id}` | Alerts (filter by `status`, including `unresolved`, plus severity, category, pipeline, schedule, execution) |
| POST | `/alerts/{id}/acknowledge`, `/alerts/{id}/resolve` | Lifecycle; resolving requires `reason` |
| GET, POST, PATCH, DELETE | `/monitoring-rules[/{id}]` | Rules: `rejection_rate`, `null_percentage`, `volume_change`, `empty_output`, `empty_input` |
| GET | `/operations/overview`, `/activity`, `/pipeline-health`, `/performance`, `/health` | Analytics from persisted measurements (`start`/`end` range) |
| GET | `/operations/executions` | History: `status[]`, `pipeline_id`, `dataset_id`, `schedule_id`, `trigger`, `q`, `sort`, `order`, `offset`, `limit` |
| GET, POST | `/operations/executions/{id}/retry` | Retry eligibility and attempt chain; start a retry (202; optional `Idempotency-Key`) |
| GET | `/operations/lineage`, `/operations/lineage/columns` | Bounded provenance graph; column lineage |
| GET | `/operations/quality`, `/schema-changes`, `/schema-compare` | Quality trend; schema drift; comparison |
| GET | `/operations/schedules/{id}/candidates` | Mode B: newer candidate datasets (detection only) |

`ExecutionResponse` gains `trigger` (`manual`/`scheduled`/`retry`), `schedule_id`,
`occurrence_id`, `retry_of_execution_id` and `next_attempt_at`.

## 6. Future modules [Planned]

| Module | Milestone | Indicative endpoints |
|--------|-----------|----------------------|
| Metrics export | later | `GET /metrics` (Prometheus, internal) |

### Failure policies and planning metrics (M4.1 refinement)

- `POST /pipelines/plan` and `POST /pipelines/{id}/versions` accept `failure_policy`
  (pipeline-specification §3.6). Invalid parameters → 422 `validation_error`. A revision with
  only `failure_policy` (no `instruction`/`answers`) creates a new version without a model call;
  the base must be `valid` (409 `version_not_valid`). Otherwise revisions keep the previous
  version's policy (or the one requested before a clarification round).
- `PipelineVersionResponse.failure_policy` (valid versions): `{mode, label,
  threshold_basis_points, rows_basis, rejection_limit, triggered_at}` — configured limits for the
  profiled row count of a registered dataset (`rows_basis` null for schema-only sources), never
  an estimate of invalid rows.
- `planning.timings`: `{total_ms, analysis_ms, planning_ms, inference_ms}` measured by the
  backend in milliseconds (microsecond precision); `analysis_ms` null when no analysis ran.
  `planning.prompt_tokens`/`completion_tokens` are `0` when no model call was made and `null`
  only when calls were made but the provider did not report usage. `planning.failure_policy`
  records the requested and applied policy.
- `GET /pipelines/compiler`: `compiler_version` 1.2.1, `spec_versions` `["1.0", "1.1"]`,
  `failure_policies` per target.

### Validation and readiness (M5)

| Method & path | Request | Success | Errors |
|---|---|---|---|
| `POST /pipelines/{id}/versions/{v}/validation` | query `refresh` (bool). Writer role; CSRF; `upload` rate-limit bucket; no model call | `201` new report, `200` cached report with identical bindings: `ValidationReportResponse` (`outcome`, `ready`, `stale`, `stale_reasons`, `cached`, `spec_hash`, `validator_version`, `compiler_version`, `policy_context_hash`, `report` with `checks`, `summary`, `requirements[]`, `policies[]`, `issues[]`, `synthetic`, `targets`, `impact`, `artifacts`, `metrics`, `limitations`) | 404 (other workspace / unknown), 409 `version_not_valid`, 503 `validation_busy`, 401/403 |
| `GET /pipelines/{id}/versions/{v}/validation` | — | `200` latest report with current staleness | 404 `validation_not_found` |
| `GET /pipelines/{id}/validations` | — | `200` `{items: [{id, version, outcome, created_at, validator_version, compiler_version, stale, summary}]}` | 404 |

`outcome`: `ready_for_approval | review_required | validation_failed | insufficient_evidence |
unsupported`. `ready` is true only for a non-stale `ready_for_approval`. Readiness is not
approval (M6).
