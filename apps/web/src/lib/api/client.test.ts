import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiRequest, apiUnavailableReason } from "@/lib/api/client";

const HEALTH = "/api/v1/health/live"; // exempt from the session check

function respond(body: () => Promise<unknown>, status = 200) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      status,
      ok: status < 400,
      headers: new Headers({ "x-request-id": "req-1" }),
      json: body,
    })),
  );
}

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (err) {
    if (err instanceof ApiError) return err;
    throw err;
  }
  throw new Error("expected a failure");
}

describe("apiRequest body handling", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reports a body that is not JSON as unreadable, with the request id", async () => {
    respond(async () => {
      throw new SyntaxError("Unexpected token < in JSON");
    });
    const err = await failure(apiRequest(HEALTH));
    expect(err.code).toBe("invalid_response");
    expect(err.requestId).toBe("req-1");
    expect(err.status).toBe(200);
  });

  it("does not report a cancelled request as an unreadable response", async () => {
    const controller = new AbortController();
    respond(async () => {
      controller.abort();
      throw new DOMException("The operation was aborted.", "AbortError");
    });
    const err = await failure(apiRequest(HEALTH, { signal: controller.signal }));
    expect(err.code).toBe("aborted");
  });

  it("reports a timeout during the body read as a timeout", async () => {
    // AbortSignal.timeout runs on the real clock: the body outlives a 5 ms timeout.
    respond(
      () =>
        new Promise((_, reject) => {
          setTimeout(() => reject(new DOMException("The operation timed out.", "TimeoutError")), 40);
        }),
    );
    const err = await failure(apiRequest(HEALTH, { timeoutMs: 5 }));
    expect(err.code).toBe("timeout");
  });

  it("reports an interrupted body as a connection problem", async () => {
    respond(async () => {
      throw new TypeError("network error");
    });
    const err = await failure(apiRequest(HEALTH));
    expect(err.code).toBe("network_error");
  });
});

describe("apiUnavailableReason", () => {
  it("refuses a missing API address and never calls fetch", async () => {
    expect(apiUnavailableReason("")).toMatch(/not configured/);
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    vi.resetModules();
    vi.doMock("@/lib/config", () => ({ publicConfig: { apiBaseUrl: "" } }));
    const client = await import("@/lib/api/client");
    const err = await client.apiRequest(HEALTH).catch((e: unknown) => e);
    expect((err as { code?: string }).code).toBe("api_unavailable");
    expect(fetchSpy).not.toHaveBeenCalled();
    vi.doUnmock("@/lib/config");
    vi.unstubAllGlobals();
  });

  it("refuses a loopback API from a hosted page but allows it locally", () => {
    expect(apiUnavailableReason("http://localhost:8000")).toBeNull(); // jsdom runs on localhost
    const original = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { hostname: "datapilot.vercel.app" } });
    try {
      expect(apiUnavailableReason("http://localhost:8000")).toMatch(/not available/);
      expect(apiUnavailableReason("https://api.example.com")).toBeNull();
    } finally {
      Object.defineProperty(window, "location", { configurable: true, value: original });
    }
  });
});
