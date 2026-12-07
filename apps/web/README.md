# DataPilot AI — Web

Next.js 16 (App Router, TypeScript, Tailwind CSS v4, shadcn/ui) frontend. See the
repository [README](../../README.md) for setup and [CLAUDE.md](../../CLAUDE.md) for conventions.

```bash
cp .env.example .env.local   # NEXT_PUBLIC_API_BASE_URL
npm install
npm run dev                  # http://localhost:3000
npm run typecheck && npm run lint && npm run build
```

## Tests

```bash
npm test                     # vitest + Testing Library (jsdom)
```

## Deploying to Vercel

- Set the project **Root Directory** to `apps/web`.
- Vercel detects the Next.js framework preset. Keep its defaults: install `npm install`,
  build `npm run build`, output `.next`.
- Set `NEXT_PUBLIC_API_BASE_URL` to the HTTPS origin of the API, with no trailing path, for
  every environment that should reach a backend. It is inlined at build time, so redeploy
  after you change it.
- Without it, or with a loopback address, the hosted app shows "The DataPilot API is not
  configured for this deployment". It never calls `localhost`.
- The API must allow the frontend origin in `CORS_ORIGINS`.
- The API must be same-site with the frontend, because the session cookie is `SameSite=Lax`.
  A `*.vercel.app` frontend cannot sign in to an API on another domain.
- For a local production build (`npm run build && npm start`), set the variable in
  `.env.local`.

Next.js 16 differs from older versions (Cache Components, async request APIs, `proxy`
instead of `middleware`). Read the bundled docs in `node_modules/next/dist/docs/` before
using an unfamiliar API — see `AGENTS.md`.
