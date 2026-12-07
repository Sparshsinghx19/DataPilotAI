/**
 * Public, browser-safe configuration.
 *
 * Only `NEXT_PUBLIC_*` variables may be read here. They are inlined into the client
 * bundle at build time, so they must never contain secrets.
 *
 * `apiBaseUrl` falls back to the local API only in development and tests. A production
 * build (`next build`, e.g. on Vercel) never targets localhost implicitly: without
 * `NEXT_PUBLIC_API_BASE_URL` it is empty and every API call fails fast with
 * `api_unavailable` (see `lib/api/client.ts::apiUrl`).
 */
const configured = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").trim().replace(/\/+$/, "");
const developmentFallback = process.env.NODE_ENV === "production" ? "" : "http://localhost:8000";

export const publicConfig = {
  apiBaseUrl: configured || developmentFallback,
} as const;
