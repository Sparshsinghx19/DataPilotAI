import { NextResponse, type NextRequest } from "next/server";

/**
 * Same-origin API proxy (M8, architecture D84).
 *
 * The browser calls `/api/v1/*` on the web app's own origin; this proxy forwards the request
 * to the API (`API_PROXY_TARGET`, server-side only). The session cookie is therefore
 * first-party on the web origin (HttpOnly, Secure, SameSite=Lax, `__Host-` prefix) and no
 * cross-site cookie or CORS relaxation is needed. The API's CSRF guard still sees the browser's
 * own `Origin` header, which must be listed in the API's `CORS_ORIGINS`.
 *
 * The proxy authenticates itself to the API with `API_PROXY_SECRET` and forwards the client
 * address the platform observed, so per-IP rate limits apply to the real visitor. Any client
 * attempt to send those headers is discarded first.
 */
export function proxy(request: NextRequest) {
  const target = process.env.API_PROXY_TARGET?.trim().replace(/\/+$/, "");
  if (!target) {
    return NextResponse.json(
      {
        error: {
          code: "api_unavailable",
          message: "The DataPilot API is not configured for this deployment.",
          request_id: null,
          details: [],
        },
      },
      { status: 503, headers: { "Cache-Control": "no-store" } },
    );
  }
  const headers = new Headers(request.headers);
  headers.delete("x-datapilot-proxy-auth");
  headers.delete("x-datapilot-client-ip");
  const secret = process.env.API_PROXY_SECRET;
  // On Vercel, x-real-ip / x-forwarded-for are set by the platform (client values are replaced).
  const clientIp =
    request.headers.get("x-real-ip")?.trim() || request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  if (secret && clientIp) {
    headers.set("x-datapilot-proxy-auth", secret);
    headers.set("x-datapilot-client-ip", clientIp);
  }
  const destination = new URL(`${target}${request.nextUrl.pathname}${request.nextUrl.search}`);
  return NextResponse.rewrite(destination, { request: { headers } });
}

export const config = {
  matcher: "/api/v1/:path*",
};
