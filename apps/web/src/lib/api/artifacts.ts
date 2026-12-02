import { publicConfig } from "@/lib/config";
import { ApiError, apiRequest, isErrorResponse, sessionHeaders, toApiError } from "@/lib/api/client";

/** Mirrors app/schemas/artifact.py (Milestone 4 compiler). */
export type CompileTarget = "pandas" | "sql" | "pyspark" | "yaml";

export interface ArtifactFile {
  path: string;
  language: string;
  sha256: string;
  bytes: number;
  content: string | null;
}

export interface ArtifactSummary {
  id: string;
  pipeline_id: string;
  version: number;
  target: CompileTarget;
  compiler_version: string;
  spec_hash: string;
  status: "compiled" | "review_required";
  requires_review: boolean;
  package_sha256: string;
  package_bytes: number;
  package_available: boolean;
  created_at: string;
}

export interface ArtifactDetail extends ArtifactSummary {
  files: ArtifactFile[];
  warnings: string[];
  manifest: Record<string, unknown> & {
    runtime?: string;
    verification?: string;
    dependencies?: string[];
    bindings?: Record<string, unknown>;
  };
}

export interface TargetSupport {
  target: CompileTarget;
  label: string;
  verification: string;
  supported: boolean;
  issues: { code: string; path: string; message: string }[];
  artifact_id: string | null;
}

export interface VersionArtifacts {
  compiler_version: string;
  requires_review: boolean;
  source_kind: string;
  targets: TargetSupport[];
  items: ArtifactSummary[];
}

const base = (pipelineId: string) => `/api/v1/pipelines/${encodeURIComponent(pipelineId)}`;

export function getVersionArtifacts(pipelineId: string, version: number, signal?: AbortSignal): Promise<VersionArtifacts> {
  return apiRequest(`${base(pipelineId)}/versions/${version}/artifacts`, { signal });
}

export function compileVersion(pipelineId: string, version: number, target: CompileTarget): Promise<ArtifactDetail> {
  return apiRequest(`${base(pipelineId)}/versions/${version}/artifacts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target }),
    timeoutMs: 60_000,
  });
}

export function getArtifact(pipelineId: string, artifactId: string, signal?: AbortSignal): Promise<ArtifactDetail> {
  return apiRequest(`${base(pipelineId)}/artifacts/${encodeURIComponent(artifactId)}`, { signal });
}

/** Deletes a stored artifact and its package (frees workspace quota); the plan version is kept. */
export function deleteArtifact(pipelineId: string, artifactId: string): Promise<void> {
  return apiRequest(`${base(pipelineId)}/artifacts/${encodeURIComponent(artifactId)}`, { method: "DELETE" });
}

/** Downloads the portable package (zip). The API refuses review-required versions (409). */
export async function downloadPackage(pipelineId: string, artifactId: string): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(
    `${publicConfig.apiBaseUrl}${base(pipelineId)}/artifacts/${encodeURIComponent(artifactId)}/package`,
    { credentials: "include", headers: sessionHeaders("GET"), signal: AbortSignal.timeout(60_000) },
  ).catch(() => {
    throw new ApiError("The API could not be reached.", "network_error", null);
  });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    if (isErrorResponse(body)) throw toApiError(response.status, body, response.headers.get("x-request-id"));
    throw new ApiError(`Download failed (${response.status}).`, "http_error", response.status);
  }
  const match = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "");
  return { blob: await response.blob(), filename: match?.[1] ?? "pipeline.zip" };
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1_000);
}
