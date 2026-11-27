import { publicConfig } from "@/lib/config";
import type { ErrorDetail, ErrorResponse } from "@/lib/api/types";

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

export interface ApiRequestOptions extends RequestInit {
  /** Non-2xx statuses whose body is still a valid `T` (e.g. 503 from the readiness probe). */
  acceptStatuses?: number[];
  timeoutMs?: number;
}

function isErrorResponse(body: unknown): body is ErrorResponse {
  return (
    typeof body === "object" &&
    body !== null &&
    "error" in body &&
    typeof (body as ErrorResponse).error?.code === "string"
  );
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { acceptStatuses = [], timeoutMs = 10_000, headers, ...init } = options;
  const url = `${publicConfig.apiBaseUrl}${path}`;
  const timeoutSignal = AbortSignal.timeout(timeoutMs);

  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers: { Accept: "application/json", ...headers },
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
  } catch {
    throw new ApiError("The API returned an unreadable response.", "invalid_response", response.status, requestId);
  }

  if (response.ok || acceptStatuses.includes(response.status)) {
    return body as T;
  }
  if (isErrorResponse(body)) {
    const { code, message, request_id, details } = body.error;
    throw new ApiError(message, code, response.status, request_id ?? requestId, details);
  }
  throw new ApiError(`Unexpected API response (${response.status}).`, "http_error", response.status, requestId);
}
