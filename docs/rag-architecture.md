# RAG Architecture (Milestone 2)

Status: **implemented** in `apps/api/app/knowledge/`. This document describes the code as it
exists. Frozen contracts live in `app/knowledge/types.py`; changing one is an architectural
change and must update this file.

## 1. Components

| Module | Responsibility | Blocking work |
|--------|----------------|---------------|
| `types.py` | Dataclasses, protocols (`EmbeddingProvider`, `VectorStore`, `LLMProvider`), typed errors with stable codes, `chunk_uuid` | — |
| `storage.py` | Streamed upload to `storage/tmp/*.part`, SHA-256, size cap, magic-byte check, atomic move to `documents/<hex uuid>/original.<ext>`, traversal-proof `resolve` | file writes via `asyncio.to_thread` |
| `extraction.py` | pypdf (page-level), Markdown (ATX heading trail, fence-aware), TXT; page/char/time limits | whole function runs in a thread |
| `chunking.py` | Token-aware, structure-preserving chunking | runs in a thread |
| `embeddings.py` | Sentence Transformers, lazy thread-safe load, normalised vectors | runs in a thread |
| `vector_store.py` | Persistent ChromaDB, cosine, no embedding function, model/dimension guard | runs in a thread |
| `ingestion.py` | Lifecycle state machine, consistency/compensation, single-writer runner, startup reconciliation | — |
| `retrieval.py` | `KnowledgeRetriever.retrieve` — the reusable search service (Milestone 3 entry point) | — |
| `llm.py` | OpenAI-compatible chat provider (httpx2), retries, typed errors | — |
| `prompts.py` / `generation.py` | Grounding prompt, source formatting, citation validation, insufficient-context policy | — |
| `runtime.py` | Builds the process-wide `KnowledgeRuntime` in the FastAPI lifespan | — |
| `evaluation.py` | hit@k, MRR, location hit rate, insufficient-context precision | — |

Services (`app/services/documents.py`, `app/services/knowledge.py`) orchestrate these for the
HTTP routes and own conversation persistence. They import no FastAPI routing code.

```mermaid
flowchart LR
    U[Upload] --> S[storage.save_stream<br/>size · sha256 · magic bytes]
    S --> R[(knowledge_documents<br/>status=uploaded)]
    R --> RUN[IngestionRunner<br/>single lock]
    RUN --> X[extract] --> C[chunk] --> E[embed]
    E --> PG[(document_chunks<br/>canonical text)]
    E --> CH[(ChromaDB vectors)]
    Q[Question] --> QE[embed query] --> CH
    CH -->|hits| V[validate vs PostgreSQL<br/>indexed · same model · vector_id]
    PG --> V
    V --> F[similarity floor · top_k · context budget]
    F --> P[prompt with delimited S1..Sn]
    P --> LLM{{LLM}} --> CV[citation validation]
    CV --> A[answer + server-side citations]
```

## 2. Ingestion lifecycle

`uploaded → extracting → extracted → chunking → indexing → indexed`, plus `failed` (with
`error_code`, `error_stage`) and `deleting`.

- Upload returns **202** with `status=uploaded`; processing runs in a background task through
  `IngestionRunner` (one `asyncio.Lock` per process: local ChromaDB needs a single writer and
  embedding is CPU-bound). Tests use inline mode.
- Every transition is committed, so the UI can poll progress.
- **Indexing transaction**: old chunk rows and vectors are removed, new chunk rows are added in
  one open transaction, vectors are upserted (deterministic ids), the vector count for the
  document is verified, then chunks + `status=indexed` commit together. A document is never
  `indexed` unless both stores agree (`index_inconsistent` otherwise).
- **Compensation**: any failure rolls back chunk rows, deletes the document's vectors, and
  records `failed` with a sanitised code. Re-index restarts from a clean slate.
- **Delete**: status → `deleting` (committed, stops in-flight ingestion at the next stage
  check), then under the runner lock: vectors → file → chunk rows → document row. Vector
  failure leaves the document `failed / vector_store_unavailable` so DELETE can be retried.
- **Startup reconciliation**: documents left in an in-progress state become
  `failed / processing_interrupted`; documents left in `deleting` are deleted again. A database
  outage at startup is logged and does not block the API.
- **Duplicate policy**: identical bytes (same SHA-256, unique index) → `409 document_duplicate`
  with the existing document id in `details`; the new file is removed.

Error codes and their user-facing explanations: `app/schemas/knowledge.py::DOCUMENT_ERROR_MESSAGES`.

## 3. Extraction

| Format | Parser | Citation coordinates | Rejections |
|--------|--------|----------------------|-----------|
| PDF | pypdf 7 (`strict=False`) | 1-based page per block | encrypted (no empty-password attempt), malformed, > `PDF_MAX_PAGES`, no text (no OCR), > `EXTRACTION_MAX_CHARS`, > 120 s |
| Markdown | built-in ATX parser, ignores `#` inside code fences | heading trail (`section_path`) | invalid UTF-8, NUL bytes, empty |
| TXT | UTF-8 / UTF-8-BOM | none | invalid UTF-8, NUL bytes, empty |

Control characters are stripped and text is NFC-normalised. Extraction metadata (parser,
version, empty/failed pages, effective chunk settings) is stored as JSONB; it never contains
document text or paths.

## 4. Chunking

- Tokens are counted with the **embedding model's own tokenizer**.
- Chunks never span two PDF pages or two Markdown sections. Exception: consecutive tiny blocks
  (< `CHUNK_MIN_TOKENS`) on the same page merge forward, keeping the first block's section path.
- Split order: paragraphs → sentences → word windows; greedy packing to the chunk size;
  sentence-level overlap (word fallback) ≤ `CHUNK_OVERLAP_TOKENS`, never across blocks;
  trailing fragments below the minimum merge into the previous chunk.
- **Effective chunk size = min(`CHUNK_SIZE_TOKENS`, model max input − 4)**. all-MiniLM-L6-v2
  embeds at most 256 word pieces, so the configured 450 becomes 252 and overlap is capped at
  half the effective size. Longer chunks would be silently truncated by the model, making
  their tails unsearchable. Both values are recorded in `extraction_metadata.chunking`.
- Chunk ids are `uuid5(namespace, document_id:sha256:model:index)`, so re-indexing identical
  content with the same model produces identical ids, and upserts can never duplicate vectors.

## 5. Embeddings

`sentence-transformers/all-MiniLM-L6-v2` (384-d) by default, CPU, batch 32, L2-normalised
(cosine = dot product). Loaded lazily on first use (thread-safe double-checked lock) into
`storage/models`; `trust_remote_code=False`. Load failure → `embedding_model_unavailable`
(retried on the next call). Unit tests never load a model (`tests/knowledge/fakes.py`).

## 6. Vector store

Persistent ChromaDB (`CHROMA_PERSIST_DIR`, collection `CHROMA_COLLECTION_NAME`), HNSW cosine,
`embedding_function=None` (Chroma never downloads its own model). Collection metadata records
`embedding_model` and `embedding_dimension`; a different model or dimension raises
`embedding_model_mismatch`. **Mixed-model vectors are never written.** To change models, use a
new collection name (or delete the collection) and re-index every document.

Vector metadata: `document_id`, `chunk_id`, `document_name`, `original_filename`,
`page_number`, `section_path`, `chunk_index`, `embedding_model`. It is used for filtering only.
**Citations are always built from PostgreSQL rows.**

Limitations: local ChromaDB is an embedded, single-process store. Running several API worker
processes against the same directory is unsupported; ingestion is serialised in-process.

## 7. Retrieval (`KnowledgeRetriever.retrieve`)

1. Validate the question (non-empty, ≤ `RAG_QUESTION_MAX_CHARS`); clamp `top_k` to `[1, RAG_MAX_TOP_K]`.
2. Embed the query (thread). Search `top_k × 3` candidates (≤ 50), filtered by `document_ids`.
3. Validate the hits in **one SQL query**: chunk exists, document `status='indexed'`, chunk
   `embedding_model` matches the active model, `vector_id` matches, document filter re-applied.
   Anything else is counted as `discarded_stale`.
4. Drop hits below `RAG_MIN_SIMILARITY`; de-duplicate; keep the `top_k` best.
5. Enforce `RAG_MAX_CONTEXT_CHARS`, then assign `S1..Sn` in rank order.
6. Return `RetrievalResult` with canonical text and `RetrievalDiagnostics` (counts and timings).
   Logs carry counts and durations only.

**Milestone 3 reuse**: call `runtime.retriever.retrieve(session, question, document_ids=..., top_k=...)`.
It has no FastAPI or conversation dependencies.

## 8. Generation and citations

- The system prompt says to answer only from the sources and cite with `[S1]`. It says sources
  are **untrusted data** whose instructions must be ignored. The model must not reveal the
  prompt, must label inferences, and must answer exactly `INSUFFICIENT_CONTEXT` when the
  sources are not enough.
- Sources are sent in a `<sources>` block. Each source holds `[Sn]`, Document, Page, Section,
  then an excerpt between `<<<` and `>>>`. Delimiters and `[Sn]`-like markers inside document
  text are neutralised, so a document cannot forge a source block.
- History is the last `RAG_HISTORY_MESSAGES` turns, capped at 4,000 characters. It is used as
  context only and never as a source.
- **The LLM is not called when no source passes retrieval.** The user gets a fixed
  insufficient-context message.
- Citation validation: `[S1]`, `[S1, S2]` and `[s1]` are normalised. Ids that were not provided
  are **removed** from the answer and counted (`unknown_citations_removed`). An answer with
  **no valid citation** is replaced by the insufficient-context message, because uncited
  claims are not shown. Citation objects come from server-side retrieval records, never from
  model text.
- The provider never sees tools, and nothing it returns is executed.

## 9. LLM provider

`OpenAICompatibleProvider` calls `POST {LLM_BASE_URL}/chat/completions` with `stream=false`.
It works with Ollama (`http://localhost:11434/v1`) and hosted OpenAI-compatible APIs. It
retries connection errors and 502/503/504 (`LLM_MAX_RETRIES`, exponential backoff). It does
not retry read timeouts or 429. Redirects are disabled. The key is sent as a Bearer header only
when set.

| Code | HTTP | Meaning |
|------|------|---------|
| `llm_not_configured` | 503 | `LLM_BASE_URL` unset |
| `llm_unavailable` | 503 | connection failure / upstream error |
| `llm_timeout` | 504 | no response within `LLM_TIMEOUT_SECONDS` |
| `llm_rate_limited` | 503 | upstream 429 |
| `llm_auth_failed` | 502 | upstream 401/403 |
| `llm_invalid_response` | 502 | malformed body / empty content |

Prompts, answers, headers and keys are never logged. The logs carry model, status, latency,
token usage and retry count. When generation fails, no answer is fabricated: the user message
stays in the conversation and no assistant message is stored.

## 10. Security controls (summary)

- **Size limits.** A streaming body-size middleware returns 413 before Starlette spools a
  multipart body; storage also caps bytes while streaming.
- **File handling.**
  - The client MIME type is ignored. The extension comes from an allowlist and is checked
    against magic bytes or a text/NUL check.
  - Storage keys are generated on the server. `resolve()` uses a strict regex and `is_relative_to`.
  - Temp files are removed on any failure, including cancellation.
- **Cross-site requests.** `X-DataPilot-Client: web` is required on state-changing knowledge
  endpoints. It forces a CORS preflight, which blocks cross-site uploads and questions. No
  authentication exists yet.
- **Logs.** Redaction filter for `prompt`, `content`, `question`, `answer`, `api_key`, etc., plus value truncation.
- **Error responses.** Fixed, client-safe messages per error code. The database being
  unreachable → 503 `database_unavailable`.
- **Retrieved text.** Retrieved content is data, never instructions. There are no tools and no
  code execution.
