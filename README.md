# DataPilot AI

Enterprise AI data engineering platform combining:

1. **Enterprise Knowledge Assistant** — RAG over internal documentation with source citations.
2. **Autonomous Pipeline Builder** — natural-language requirements → validated, allowlisted
   pipeline specifications → generated code → human approval → sandboxed execution.

**Status:** Milestones 0-2 are implemented: foundation, dataset management, and the Knowledge
Assistant (PostgreSQL verification still pending). Pipeline Builder is not
started. See [docs/implementation-roadmap.md](docs/implementation-roadmap.md).

## Repository layout

```
apps/
  api/            FastAPI backend (Python 3.12, uv)
  web/            Next.js 16 frontend (TypeScript, Tailwind v4, shadcn/ui)
docs/             Architecture, pipeline spec, API spec, roadmap
infrastructure/   Container and monitoring assets (populated in later milestones)
scripts/          Developer scripts (verify.ps1 runs every quality gate)
docker-compose.yml  Local PostgreSQL + Redis
.env.example      Configuration template (copy to .env)
CLAUDE.md         Engineering guidance for contributors and coding agents
```

## Prerequisites

- Node.js ≥ 20.9 (developed on 22) and npm
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 automatically)
- Docker Desktop with Compose v2

## Quick start

```bash
# 1. Configuration (set real local passwords in .env)
cp .env.example .env
cp apps/web/.env.example apps/web/.env.local

# 2. Infrastructure
docker compose up -d
docker compose ps                     # postgres and redis: healthy

# 3. API  →  http://localhost:8000/docs
cd apps/api
uv sync
uv run uvicorn app.main:create_app --factory --reload --port 8000

# 4. Web  →  http://localhost:3000
cd apps/web
npm install
npm run dev
```

The dashboard's **System status** card calls `GET /api/v1/health/ready` and shows the real
state of the API, PostgreSQL, and Redis.

## Knowledge Assistant quick start

```bash
cd apps/api && uv run alembic upgrade head      # needs Postgres from docker compose
ollama pull qwen2.5:3b                           # 3B+ recommended; 1.5B emits no citations
# in .env: LLM_BASE_URL=http://127.0.0.1:11434/v1  LLM_MODEL=qwen2.5:3b
```

Open http://localhost:3000/knowledge, upload a PDF, Markdown or text file, and ask a question. The
embedding model (about 90 MB) downloads on first use. With `LLM_BASE_URL` unset, indexing and
retrieval work but answers are disabled. Small models may not emit citations; their answers are
withheld. New settings are documented in `.env.example`; full guide in
[docs/knowledge-assistant.md](docs/knowledge-assistant.md).

## Quality checks

```bash
# Backend (apps/api)
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
DATAPILOT_INTEGRATION=1 uv run pytest -m integration   # needs docker compose up

# Frontend (apps/web)
npm run typecheck && npm run lint && npm run build
```

Or run everything: `powershell -ExecutionPolicy Bypass -File scripts/verify.ps1`.

## Configuration

| Variable | Used by | Default | Notes |
|----------|---------|---------|-------|
| `APP_ENV` | API | `development` | `production` disables `/docs` and `/openapi.json` |
| `LOG_LEVEL` | API | `INFO` | |
| `LOG_FORMAT` | API | `json` | `console` for local readability |
| `CORS_ORIGINS` | API | `http://localhost:3000` | Comma-separated; `*` is rejected |
| `HEALTH_CHECK_TIMEOUT_SECONDS` | API | `2` | Per-dependency readiness timeout |
| `POSTGRES_HOST` / `POSTGRES_PORT` | API, Compose | `127.0.0.1` / `5432` | |
| `POSTGRES_USER` / `POSTGRES_DB` | API, Compose | `datapilot` | |
| `POSTGRES_PASSWORD` | API, Compose | — (required) | |
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_DB` | API, Compose | `127.0.0.1` / `6379` / `0` | |
| `REDIS_PASSWORD` | API, Compose | — (required by Compose) | |
| `NEXT_PUBLIC_API_BASE_URL` | Web | `http://localhost:8000` in development only; none in production builds | Public; inlined at build time. Required for a working hosted build (HTTPS API origin) |

## Documentation

- [CLAUDE.md](CLAUDE.md) — conventions, security rules, workflow
- [docs/architecture.md](docs/architecture.md)
- [docs/pipeline-specification.md](docs/pipeline-specification.md)
- [docs/api-specification.md](docs/api-specification.md)
- [docs/knowledge-assistant.md](docs/knowledge-assistant.md)
- [docs/rag-architecture.md](docs/rag-architecture.md)
- [docs/rag-evaluation.md](docs/rag-evaluation.md)
- [docs/implementation-roadmap.md](docs/implementation-roadmap.md)
