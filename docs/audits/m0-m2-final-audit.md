# M0–M2 Final Audit (pre-M3)

Date: 2026-11-26. Scope: M0 foundation, M1 datasets, M2 Knowledge Assistant, as specified in
`CLAUDE.md` and `docs/implementation-roadmap.md`. Verdict: **CONDITIONAL GO** for M3.

Evidence labels: **V** = verified in this audit or the 2026-11-26 runtime-debugging session
against live services; **T** = covered by passing automated tests only; **A** = assumed or
not checked.

## 1. Expectations vs. implementation

| Area | Expected | Actual | Evidence |
|------|----------|--------|----------|
| M0 API | Factory, typed settings, error envelope, request IDs, CORS allowlist, live/ready | Implemented | V (ready 200, 503 + recovery), T |
| M0 infra | Compose Postgres 17 + Redis 7.4, localhost-only ports, required passwords | Implemented; hosts default to `127.0.0.1` (decision D22) | V |
| M0 web | Next.js 16 shell, honest status/empty states | Implemented; error states fixed so failures no longer render as zero or empty | V (build), T |
| M1 ingest | CSV upload, size/type validation, SHA-256, persistence | Implemented | V (201; non-CSV 400; empty 422) |
| M1 profile | Schema, quality, bounded preview | Implemented | V (correct null %, duplicates, types) |
| M1 UI | Real data, no mock metrics | Implemented | T + build; browser not re-checked (A) |
| M2 ingest | PDF/MD/TXT extraction, token-aware chunking, embeddings, ChromaDB | Implemented | V (TXT, MD live), PDF: T + earlier live SQLite run |
| M2 retrieval | Similarity floor, document filter, stale-vector guard | Implemented | V (scoped query excluded out-of-scope doc) |
| M2 answers | Grounded, server-validated citations, `insufficient_context` | Implemented | V (`[S1]` cited answer via qwen2.5:3b; unrelated question refused without an LLM call) |
| M2 lifecycle | Duplicate 409, re-index without duplicate vectors, delete removes vectors | Implemented | V (409; vectors 79→79 on re-index, 79→78 on delete; GET after delete 404) |
| M2 persistence | Conversations and messages with citations | Implemented | V |
| M2 security | CSRF header guard, untrusted-document delimiting | Implemented | V (403 without header), T (prompt-injection tests) |
| Consistency | Postgres chunks = Chroma vectors | 78 = 78 | V |
| Migrations | Head matches models | `0002`, `alembic check` clean | V |

## 2. Findings

Critical: **none open.** Fixed during the 2026-11-26 runtime-debugging session:
IPv6 `localhost` connect timeouts (readiness 503, endpoint 500s, Alembic `WinError 1225`),
model/migration drift on `datasets.storage_key`, and frontend error states shown as zero or
empty.

Non-critical deviations (not fixed: no runtime impact, out of scope for this audit):
1. `app/services/dataset.py` imports `fastapi.UploadFile` (CLAUDE.md §5: no FastAPI in
   services). Only `ingest_dataset` is affected; the read functions are framework-free.
2. The LLM provider interface (`LLMProvider` Protocol, `OpenAICompatibleProvider`) lives in
   `app/knowledge/` instead of the planned `app/ai/`. It is vendor-neutral, as required by
   CLAUDE.md §6.10.
3. `ChatRequest` has no structured-output (`response_format`/JSON mode) option.
4. Validation error details include the Pydantic message, which can quote one offending
   character (for example ``found `n` at 0``). The full input value is not echoed.

## 3. Verification results (actual)

- Full regression after the last code change: `scripts/verify.ps1` passed (ruff, format,
  mypy strict, pytest **303 passed, 2 skipped**, web typecheck, lint, build); vitest
  **20 passed**; `DATAPILOT_INTEGRATION=1 pytest -m integration` **2 passed**.
- This audit made documentation changes only, so the suite was not rerun.
- Live HTTP smoke (this audit): readiness 200; duplicate upload 409; Markdown indexed;
  filtered query `insufficient_context` with no sources from out-of-scope documents;
  re-index 202 → indexed; delete 204 → 404; delete without CSRF header 403; CSV rejection
  400/422; invalid UUID 422 with envelope; Redis stopped → ready 503 (`timeout`, about 2 s) →
  restarted → ready 200 within 1 s, datasets 200. No unexpected errors in the API log.

## 4. Remaining limitations

- Browser checks of the upload, delete and re-index buttons, and of tablet and mobile
  layouts, are still open (A).
- PDF extraction cannot be force-killed (move it to a subprocess or the M6 worker).
- The first embedding load downloads the model (about 70 s; needs Hugging Face access).
- Answer quality depends on the model: `qwen2.5:1.5b` emits no citation markers.
- No auth (single-user local development only), no streaming responses, no evaluation endpoint.
- Test data from these sessions is still present (dataset `orders`, document
  `refund-policy.txt`, one conversation).

## 5. M3 readiness

- Dataset metadata: `get_dataset`, `get_dataset_schema`, `get_dataset_quality` and
  `list_datasets` take an `AsyncSession` and return Pydantic schemas, so they can be reused
  directly for planning context (code inspection; T).
- Retrieval: `KnowledgeRetriever.retrieve` is reusable through `KnowledgeRuntime` (code
  inspection).
- LLM: `LLMProvider.complete(ChatRequest)` is reusable. M3 must validate structured output
  through Pydantic with a bounded repair step, which is already in the M3 plan. Adding an
  optional `response_format` is a small, contained change.
- Not present (M3 scope): `PipelineSpec` models, operation registry, LangGraph, spec tables.

Conditions for GO: (1) put new LLM workflows behind the existing `LLMProvider` Protocol
(re-export it, do not duplicate it); (2) keep FastAPI types out of new M3 services.
