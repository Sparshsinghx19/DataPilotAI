# Knowledge Assistant (Milestone 2)

Retrieval-augmented Q&A over uploaded documents. Answers are grounded in retrieved chunks and
carry citations that the server validates. Design details: [rag-architecture.md](rag-architecture.md).
API: [api-specification.md](api-specification.md). Retrieval numbers: [rag-evaluation.md](rag-evaluation.md).

## What it does

1. Upload PDF, Markdown (`.md`/`.markdown`) or text (`.txt`) documents. Text is extracted, chunked,
   embedded (Sentence Transformers) and indexed in ChromaDB. Canonical chunks live in the database.
2. Ask a question. The API retrieves the top chunks, drops those below `RAG_MIN_SIMILARITY`, and
   asks an OpenAI-compatible LLM to answer from them using `[S1]`-style markers.
3. The server resolves markers to real sources. Unknown markers are removed. An answer with no valid
   citation is withheld and returned as `insufficient_context`. If nothing passes the similarity
   floor, the LLM is not called.
4. Conversations and their citations are stored and reloadable.

## Local setup

From the repository root, with `.env` created from `.env.example` (see the main README for Postgres/Redis).

```bash
docker compose up -d

cd apps/api
uv sync
uv run alembic upgrade head          # head is 0002 (knowledge tables)

# LLM via Ollama (any OpenAI-compatible endpoint works)
ollama pull qwen2.5:1.5b             # or the model named in LLM_MODEL
# in .env:  LLM_BASE_URL=http://localhost:11434/v1   LLM_MODEL=qwen2.5:1.5b

uv run uvicorn app.main:create_app --factory --reload --port 8000

cd ../web
npm install
npm run dev                          # http://localhost:3000/knowledge
```

- First use downloads the embedding model (`all-MiniLM-L6-v2`, about 90 MB) into `STORAGE_DIR/models`.
  If the download is blocked, documents fail with `embedding_model_unavailable`.
- With `LLM_BASE_URL` unset, upload, indexing and retrieval work; queries that reach generation
  return `503 llm_not_configured`.
- Changing `EMBEDDING_MODEL_NAME` requires a new `CHROMA_COLLECTION_NAME` and re-indexing
  (`embedding_model_mismatch` otherwise).

## Settings

All read through `app.core.config.Settings`; template in [`.env.example`](../.env.example).

| Variable | Default | Meaning |
|----------|---------|---------|
| `STORAGE_DIR` | `<repo>/storage` | Root for uploaded files and the model cache. Relative paths resolve against the repository root. |
| `DOCUMENT_MAX_BYTES` | `26214400` (25 MB) | Max upload size (1 KB to 200 MB). |
| `PDF_MAX_PAGES` | `500` | Max pages per PDF (1 to 5000). |
| `EXTRACTION_MAX_CHARS` | `5000000` | Max extracted characters per document (min 10000). |
| `CHUNK_SIZE_TOKENS` | `450` | Target chunk size in embedding-tokenizer tokens (50 to 2000). Effective size is capped by the model (see limitations). |
| `CHUNK_OVERLAP_TOKENS` | `80` | Overlap between chunks; must be below chunk size. |
| `CHUNK_MIN_TOKENS` | `40` | Minimum chunk size; must not exceed chunk size. |
| `EMBEDDING_MODEL_NAME` | `sentence-transformers/all-MiniLM-L6-v2` | Embedding model. |
| `EMBEDDING_BATCH_SIZE` | `32` | Embedding batch size (1 to 512). |
| `EMBEDDING_DEVICE` | `cpu` | Torch device string. |
| `CHROMA_PERSIST_DIR` | `<repo>/storage/chroma` | Persistent ChromaDB directory. |
| `CHROMA_COLLECTION_NAME` | `datapilot_knowledge` | Collection name (3 to 63 chars: letters, digits, `_`, `-`). |
| `RAG_TOP_K` | `5` | Default chunks retrieved (1 to 10); must not exceed `RAG_MAX_TOP_K`. |
| `RAG_MAX_TOP_K` | `10` | Upper bound for per-request `top_k`. |
| `RAG_MIN_SIMILARITY` | `0.40` | Cosine floor for a chunk to count as evidence. Calibrated in [rag-evaluation.md](rag-evaluation.md). |
| `RAG_MAX_CONTEXT_CHARS` | `12000` | Max characters of chunk text sent to the LLM. |
| `RAG_HISTORY_MESSAGES` | `6` | Prior conversation messages included in the prompt (0 to 20). |
| `RAG_QUESTION_MAX_CHARS` | `2000` | Max question length. |
| `LLM_BASE_URL` | unset | OpenAI-compatible base URL. Unset disables generation. Must start with `http://` or `https://`. |
| `LLM_API_KEY` | unset | Bearer key for hosted providers (secret). |
| `LLM_MODEL` | `qwen2.5:1.5b` | Model name sent to the provider. |
| `LLM_TIMEOUT_SECONDS` | `60` | Per-request timeout. |
| `LLM_MAX_RETRIES` | `1` | Retries for transient failures (0 to 5). |
| `LLM_TEMPERATURE` | `0.1` | Sampling temperature (0 to 2). |
| `LLM_MAX_TOKENS` | `800` | Max completion tokens (16 to 8192). |

## UI walkthrough (`/knowledge`)

- **Overview strip**: counts of indexed documents, processing, failed, and indexed chunks, plus
  health of the embedding model, vector store and language model (from `GET /knowledge/status`).
- **Documents panel**: upload by file picker or drag-and-drop. Indexed and failed documents offer
  re-index; delete asks for confirmation. The list polls every 2.5 s while any document is processing.
- **Conversations**: the active conversation id is kept in the URL (`?conversation=<id>`), so a
  reload reopens it. Messages and citations are persisted.
- **Answers**: `[S1]` markers render as buttons. Clicking one opens a side sheet with the document
  name, page or section, similarity and the supporting excerpt. `insufficient_context` answers are
  shown as such.

## Access model

Single user, no authentication. Every state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`
under `/api/v1/documents` and `/api/v1/knowledge`) must send `X-DataPilot-Client: web`, otherwise
`403 client_header_required`. This is a CSRF guard, not authentication: a browser cannot add a custom
header cross-origin without a CORS preflight, and only `CORS_ORIGINS` are allowed. Do not expose the
API to untrusted networks.

## Known limitations

- No authentication, authorization or multi-tenancy; one shared document set.
- ChromaDB runs as a local persistent client with a single in-process writer. Run one API process.
- No OCR. Scanned PDFs fail with `document_empty`.
- PDF extraction runs in a thread and cannot be force-killed once started (deferred: move to a
  subprocess or the M6 worker).
- `all-MiniLM-L6-v2` accepts 256 tokens, so the effective chunk size is capped at 252 tokens
  regardless of `CHUNK_SIZE_TOKENS`.
- Small local models may not emit `[Sn]` markers. Their answers are withheld as
  `insufficient_context`. Observed with `qwen2.5:1.5b`; see [rag-evaluation.md](rag-evaluation.md).
- The status card's embedding state can read "not loaded" until documents change.
- Not yet verified against a live PostgreSQL / `alembic upgrade head` (Docker daemon was
  unavailable). The live run used SQLite; offline SQL for migration 0002 is tested.
- Browser checks of upload/delete/re-index actions, the citation sheet and tablet/mobile layouts are pending.
