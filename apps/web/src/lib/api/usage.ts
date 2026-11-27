import { apiRequest } from "@/lib/api/client";

/** Mirrors app/schemas/usage.py. Every value is measured server-side; nothing is estimated. */
export interface Meter {
  used: number;
  limit: number;
}

export interface AIUsage {
  requests_today: Meter;
  tokens_this_month: Meter;
  requests_this_month: number;
  /** Calls whose provider reported no token counts (shown as such, never estimated). */
  requests_without_token_counts: number;
  in_flight: Meter;
  day_resets_at: string;
  month_resets_at: string;
}

export interface RateLimitInfo {
  bucket: "api" | "upload" | "ai" | "reindex" | string;
  limit: number;
  window_seconds: number;
}

export interface WorkspaceUsage {
  workspace_id: string;
  storage_bytes: Meter;
  datasets: Meter;
  documents: Meter;
  indexed_chunks: Meter;
  ingestion_in_progress: Meter;
  ai: AIUsage;
  max_dataset_upload_bytes: number;
  max_document_upload_bytes: number;
  rate_limits: RateLimitInfo[];
}

export function getWorkspaceUsage(signal?: AbortSignal): Promise<WorkspaceUsage> {
  return apiRequest<WorkspaceUsage>("/api/v1/workspace/usage", { signal, cache: "no-store" });
}

/** Error codes that mean "a workspace limit was hit" (quota or rate limit). */
export const LIMIT_ERROR_CODES = new Set([
  "quota_exceeded",
  "rate_limited",
  "too_many_concurrent_operations",
]);
