import { publicConfig } from "@/lib/config";
import { getActiveWorkspaceId, notifySessionExpired, sessionAllowsRequests } from "@/lib/api/session";
import type { ErrorDetail, ErrorResponse } from "@/lib/api/types";

/** CSRF guard header the API requires on every POST/PUT/PATCH/DELETE. Not a secret. */
export const CLIENT_HEADER = { "X-DataPilot-Client": "web" } as const;
const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const AUTH_EXEMPT_PREFIXES = ["/api/v1/auth/", "/api/v1/health/"];

/**
 * Headers every API call carries: CSRF guard on unsafe methods and the active workspace.
 * The API re-checks workspace membership server-side; this header is only a selection.
 */
export function sessionHeaders(method: string | undefined): Record<string, string> {
  const headers: Record<string, string> = {};
  if (UNSAFE_METHODS.has((method ?? "GET").toUpperCase())) Object.assign(headers, CLIENT_HEADER);
  const workspaceId = getActiveWorkspaceId();
  if (workspaceId) headers["X-Workspace-Id"] = workspaceId;
  return headers;
}

/** Shared handling for a parsed error envelope: an ended session triggers the sign-in flow. */
export function toApiError(status: number, body: ErrorResponse, fallbackRequestId: string | null): ApiError {
  const { code, message, request_id, details } = body.error;
  if (status === 401 && code === "unauthenticated") notifySessionExpired();
  return new ApiError(message, code, status, request_id ?? fallbackRequestId, details);
}

/** Raised for any failed API call: HTTP error envelope, unreachable API, or malformed body. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly code: string,
    readonly status: number | null,
    readonly requestId: string | null = null,
    readonly details: ErrorDetail[] = [],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const LOOPBACK = /^(localhost|127\.0\.0\.1|\[::1\])$/i;

/**
 * Why the configured API cannot serve this page, or null when it can. A hosted page must never
 * call a loopback API: that would reach the visitor's own machine, not DataPilot.
 */
export function apiUnavailableReason(
  base: string = publicConfig.apiBaseUrl,
  sameOrigin: boolean = publicConfig.apiSameOrigin,
): string | null {
  if (sameOrigin) return null; // the web app's own /api/v1 proxy (src/proxy.ts)
  if (!base) return "The DataPilot API is not configured for this deployment.";
  if (typeof window === "undefined") return null;
  try {
    if (LOOPBACK.test(new URL(base).hostname) && !LOOPBACK.test(window.location.hostname)) {
      return "The DataPilot API is not available for this deployment.";
    }
  } catch {
    return "The DataPilot API address is invalid.";
  }
  return null;
}

/** Absolute API URL for a path; throws `api_unavailable` instead of calling a missing backend. */
export function apiUrl(path: string): string {
  const reason = apiUnavailableReason();
  if (reason) throw new ApiError(reason, "api_unavailable", null);
  return `${publicConfig.apiBaseUrl}${path}`;
}

export interface ApiRequestOptions extends RequestInit {
  /** Non-2xx statuses whose body is still a valid `T` (e.g. 503 from the readiness probe). */
  acceptStatuses?: number[];
  timeoutMs?: number;
}

export function isErrorResponse(body: unknown): body is ErrorResponse {
  return (
    typeof body === "object" &&
    body !== null &&
    "error" in body &&
    typeof (body as ErrorResponse).error?.code === "string"
  );
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { acceptStatuses = [], timeoutMs = 10_000, headers, ...init } = options;
  // Data calls wait for the initial session check; auth and health calls never do.
  if (
    !AUTH_EXEMPT_PREFIXES.some((prefix) => path.startsWith(prefix)) &&
    !(await sessionAllowsRequests())
  ) {
    throw new ApiError("Authentication required.", "unauthenticated", 401);
  }
  const url = apiUrl(path);
  const timeoutSignal = AbortSignal.timeout(timeoutMs);

  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      // The session is an HttpOnly cookie on the API origin.
      credentials: "include",
      headers: { Accept: "application/json", ...sessionHeaders(init.method), ...headers },
      signal: init.signal ? AbortSignal.any([init.signal, timeoutSignal]) : timeoutSignal,
    });
  } catch (cause) {
    const timedOut = cause instanceof DOMException && cause.name === "TimeoutError";
    throw new ApiError(
      timedOut ? "The API did not respond in time." : "The API could not be reached.",
      timedOut ? "timeout" : "network_error",
      null,
    );
  }

  const requestId = response.headers.get("x-request-id");
  // 204 No Content has no body to parse (e.g. DELETE). Callers type these as `void`.
  if (response.status === 204) {
    return undefined as T;
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch (cause) {
    // The body read is aborted by the same signals as the request. A cancelled request (the
    // caller's signal) or a timeout is not a malformed response; only a body that arrived and is
    // not JSON is reported as unreadable.
    if (init.signal?.aborted) {
      throw new ApiError("The request was cancelled.", "aborted", response.status, requestId);
    }
    if (timeoutSignal.aborted) {
      throw new ApiError("The API did not respond in time.", "timeout", response.status, requestId);
    }
    if (cause instanceof TypeError) {
      throw new ApiError("The connection to the API was interrupted.", "network_error", response.status, requestId);
    }
    throw new ApiError("The API returned an unreadable response.", "invalid_response", response.status, requestId);
  }

  if (response.ok || acceptStatuses.includes(response.status)) {
    return body as T;
  }
  if (isErrorResponse(body)) {
    throw toApiError(response.status, body, requestId);
  }
  throw new ApiError(`Unexpected API response (${response.status}).`, "http_error", response.status, requestId);
}
