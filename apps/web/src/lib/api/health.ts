import { apiRequest } from "@/lib/api/client";
import type { ReadinessResponse } from "@/lib/api/types";

/** Resolves for both 200 (ready) and 503 (not ready); both carry per-dependency results. */
export function getReadiness(signal?: AbortSignal): Promise<ReadinessResponse> {
  return apiRequest<ReadinessResponse>("/api/v1/health/ready", { signal, acceptStatuses: [503] });
}
