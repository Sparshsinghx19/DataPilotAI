/**
 * Public, browser-safe configuration.
 *
 * Only `NEXT_PUBLIC_*` variables may be read here. They are inlined into the client
 * bundle at build time, so they must never contain secrets.
 */
export const publicConfig = {
  apiBaseUrl: (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000").replace(/\/+$/, ""),
} as const;
