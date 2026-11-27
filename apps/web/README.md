# DataPilot AI — Web

Next.js 16 (App Router, TypeScript, Tailwind CSS v4, shadcn/ui) frontend. See the
repository [README](../../README.md) for setup and [CLAUDE.md](../../CLAUDE.md) for conventions.

```bash
cp .env.example .env.local   # NEXT_PUBLIC_API_BASE_URL
npm install
npm run dev                  # http://localhost:3000
npm run typecheck && npm run lint && npm run build
```

Next.js 16 differs from older versions (Cache Components, async request APIs, `proxy`
instead of `middleware`). Read the bundled docs in `node_modules/next/dist/docs/` before
using an unfamiliar API — see `AGENTS.md`.
