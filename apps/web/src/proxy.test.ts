import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { proxy } from "@/proxy";

function rewrittenHeaders(res: Response): Record<string, string | null> {
  // NextResponse.rewrite carries the upstream request headers as x-middleware-request-* entries.
  const get = (name: string) => res.headers.get(`x-middleware-request-${name}`);
  return {
    auth: get("x-datapilot-proxy-auth"),
    ip: get("x-datapilot-client-ip"),
    origin: get("origin"),
  };
}

describe("same-origin API proxy", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("answers 503 api_unavailable when no API is configured", async () => {
    vi.stubEnv("API_PROXY_TARGET", "");
    const res = proxy(new NextRequest("https://app.example.com/api/v1/auth/me"));
    expect(res.status).toBe(503);
    expect((await res.json()).error.code).toBe("api_unavailable");
  });

  it("rewrites to the API, replaces spoofed trust headers and keeps the browser Origin", () => {
    vi.stubEnv("API_PROXY_TARGET", "https://api.example.com/");
    vi.stubEnv("API_PROXY_SECRET", "server-only-secret");
    const req = new NextRequest("https://app.example.com/api/v1/datasets?limit=5", {
      headers: {
        origin: "https://app.example.com",
        "x-real-ip": "198.51.100.7",
        "x-datapilot-proxy-auth": "forged",
        "x-datapilot-client-ip": "1.1.1.1",
      },
    });
    const res = proxy(req);
    expect(res.headers.get("x-middleware-rewrite")).toBe("https://api.example.com/api/v1/datasets?limit=5");
    expect(rewrittenHeaders(res)).toEqual({ auth: "server-only-secret", ip: "198.51.100.7", origin: "https://app.example.com" });
  });

  it("forwards no trust headers without a secret", () => {
    vi.stubEnv("API_PROXY_TARGET", "https://api.example.com");
    vi.stubEnv("API_PROXY_SECRET", "");
    const req = new NextRequest("https://app.example.com/api/v1/auth/me", {
      headers: { "x-datapilot-proxy-auth": "forged", "x-real-ip": "198.51.100.7" },
    });
    const h = rewrittenHeaders(proxy(req));
    expect(h.auth).toBeNull();
    expect(h.ip).toBeNull();
  });
});
