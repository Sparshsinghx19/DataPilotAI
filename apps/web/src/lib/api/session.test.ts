import { beforeEach, describe, expect, it, vi } from "vitest";

import { sessionHeaders, toApiError } from "@/lib/api/client";
import { SESSION_EXPIRED_EVENT, setActiveWorkspaceId } from "@/lib/api/session";
import { isPublicRoute, safeNext } from "@/components/auth/auth-gate";

describe("sessionHeaders", () => {
  beforeEach(() => setActiveWorkspaceId(null));

  it("adds the CSRF header only to unsafe methods", () => {
    expect(sessionHeaders("GET")).toEqual({});
    expect(sessionHeaders(undefined)).toEqual({});
    for (const method of ["POST", "put", "PATCH", "DELETE"]) {
      expect(sessionHeaders(method)).toEqual({ "X-DataPilot-Client": "web" });
    }
  });

  it("sends the selected workspace", () => {
    setActiveWorkspaceId("ws-1");
    expect(sessionHeaders("GET")).toEqual({ "X-Workspace-Id": "ws-1" });
  });
});

describe("toApiError", () => {
  const envelope = (code: string) => ({
    error: { code, message: "m", request_id: "r", details: [] },
  });

  it("signals an ended session only for 401 unauthenticated", () => {
    const listener = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, listener);
    toApiError(401, envelope("invalid_credentials"), null);
    toApiError(404, envelope("document_not_found"), null);
    expect(listener).not.toHaveBeenCalled();
    const err = toApiError(401, envelope("unauthenticated"), null);
    expect(listener).toHaveBeenCalledTimes(1);
    expect(err.code).toBe("unauthenticated");
    window.removeEventListener(SESSION_EXPIRED_EVENT, listener);
  });
});

describe("post-login redirect", () => {
  it("accepts only same-origin relative paths", () => {
    expect(safeNext("/knowledge?conversation=1")).toBe("/knowledge?conversation=1");
    for (const bad of [null, "", "https://evil.example", "//evil.example", "/\\evil","javascript:x"]) {
      expect(safeNext(bad)).toBe("/");
    }
    expect(safeNext("/login")).toBe("/");
  });

  it("knows the public routes", () => {
    expect(isPublicRoute("/login")).toBe(true);
    expect(isPublicRoute("/register")).toBe(true);
    expect(isPublicRoute("/datasets")).toBe(false);
    expect(isPublicRoute("/loginx")).toBe(false);
  });
});

describe("session check gate", () => {
  it("holds data requests until the check settles and blocks them without a session", async () => {
    const { beginAuthCheck, sessionAllowsRequests, setSessionState } = await import("@/lib/api/session");
    beginAuthCheck();
    let settled: boolean | null = null;
    const waiting = sessionAllowsRequests().then((ok) => (settled = ok));
    await Promise.resolve();
    expect(settled).toBeNull(); // still pending
    setSessionState("none");
    await waiting;
    expect(settled).toBe(false);
    setSessionState("active");
    expect(await sessionAllowsRequests()).toBe(true);
    setSessionState("unknown");
    expect(await sessionAllowsRequests()).toBe(true);
  });
});
