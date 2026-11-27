# Milestone 2 — Handoff (2026-11-25)

## Verified
- Backend: ruff, ruff format, mypy (49 files) clean. `uv run pytest`: **303 passed, 2 skipped**. The 2 skipped are opt-in real-model and Postgres integration tests.
- Frontend: typecheck, lint, `npm test` (20/20) and production build all pass.
- Live stack: real MiniLM, persistent ChromaDB and Ollama `qwen2.5:3b`, with **SQLite instead of PostgreSQL**. Verified:
  - upload and indexing, including PDF page numbers
  - re-index without duplicates
  - 409 on a duplicate upload
  - delete removes vectors
  - grounded answers with validated `[S1]` citations
  - unsupported question → insufficient_context, no LLM call
  - UI chat and the citation sheet
  - conversation reload via `?conversation=` on the production build
- Real-model retrieval evaluation and the live LLM spot checks are in docs/rag-evaluation.md.

## Not verified
- PostgreSQL / `alembic upgrade head` on a live database (Docker daemon not running). Offline migration SQL is tested.
- UI upload, delete and re-index *buttons* (the same flows were verified through the API), and tablet/mobile layouts.

## Next steps
1. `docker compose up -d`, then `cd apps/api && uv run alembic upgrade head` and `DATAPILOT_INTEGRATION=1 uv run pytest -m integration`.
2. Click through upload, delete and re-index in the UI; check tablet/mobile widths.
3. Follow-up: run PDF extraction in a subprocess or the M6 worker so it can be force-stopped.
4. Milestone 3 entry point: `runtime.retriever.retrieve(session, question, document_ids=..., top_k=...)`.
