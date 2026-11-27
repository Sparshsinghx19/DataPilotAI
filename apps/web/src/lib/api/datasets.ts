import { ApiError, apiRequest } from "@/lib/api/client";
import type {
  Dataset,
  DatasetListResponse,
  DatasetPreviewResponse,
  DatasetQualityResponse,
  DatasetSchemaResponse,
  ErrorResponse,
} from "@/lib/api/types";
import { publicConfig } from "@/lib/config";

function isErrorResponse(body: unknown): body is ErrorResponse {
  return (
    typeof body === "object" &&
    body !== null &&
    "error" in body &&
    typeof (body as ErrorResponse).error?.code === "string"
  );
}

export function listDatasets(
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<DatasetListResponse> {
  const query = new URLSearchParams();
  if (params?.limit !== undefined) query.set("limit", String(params.limit));
  if (params?.offset !== undefined) query.set("offset", String(params.offset));
  const qs = query.toString();
  return apiRequest<DatasetListResponse>(`/api/v1/datasets${qs ? `?${qs}` : ""}`, { signal });
}

export function getDataset(id: string, signal?: AbortSignal): Promise<Dataset> {
  return apiRequest<Dataset>(`/api/v1/datasets/${id}`, { signal });
}

export function getDatasetSchema(id: string, signal?: AbortSignal): Promise<DatasetSchemaResponse> {
  return apiRequest<DatasetSchemaResponse>(`/api/v1/datasets/${id}/schema`, { signal });
}

export function getDatasetQuality(id: string, signal?: AbortSignal): Promise<DatasetQualityResponse> {
  return apiRequest<DatasetQualityResponse>(`/api/v1/datasets/${id}/quality`, { signal });
}

export function getDatasetPreview(
  id: string,
  limit: number = 50,
  signal?: AbortSignal,
): Promise<DatasetPreviewResponse> {
  return apiRequest<DatasetPreviewResponse>(`/api/v1/datasets/${id}/preview?limit=${limit}`, {
    signal,
  });
}

export async function uploadDataset(file: File, name?: string): Promise<Dataset> {
  const formData = new FormData();
  formData.append("file", file);
  if (name && name.trim()) {
    formData.append("name", name.trim());
  }

  const url = `${publicConfig.apiBaseUrl}/api/v1/datasets`;
  const timeoutSignal = AbortSignal.timeout(60_000); // 60s for larger uploads

  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      body: formData,
      headers: {
        Accept: "application/json",
      },
      signal: timeoutSignal,
    });
  } catch (cause) {
    const timedOut = cause instanceof DOMException && cause.name === "TimeoutError";
    throw new ApiError(
      timedOut ? "The upload did not complete in time." : "The API could not be reached.",
      timedOut ? "timeout" : "network_error",
      null,
    );
  }

  const requestId = response.headers.get("x-request-id");
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError(
      "The API returned an unreadable response.",
      "invalid_response",
      response.status,
      requestId,
    );
  }

  if (response.ok) {
    return body as Dataset;
  }
  if (isErrorResponse(body)) {
    const { code, message, request_id, details } = body.error;
    throw new ApiError(message, code, response.status, request_id ?? requestId, details);
  }
  throw new ApiError(`Unexpected API response (${response.status}).`, "http_error", response.status, requestId);
}
