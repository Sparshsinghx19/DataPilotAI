import { ApiError, apiRequest, isErrorResponse, sessionHeaders, toApiError } from "@/lib/api/client";
import { publicConfig } from "@/lib/config";

/** Mirrors app/schemas/execution.py (Milestone 6). */
export type ExecutionStatus =
  | "queued"
  | "preparing"
  | "running"
  | "cancelling"
  | "succeeded"
  | "succeeded_with_warnings"
  | "failed"
  | "cancelled"
  | "timed_out";

export const TERMINAL: ReadonlySet<ExecutionStatus> = new Set([
  "succeeded",
  "succeeded_with_warnings",
  "failed",
  "cancelled",
  "timed_out",
]);

export interface TargetCapability {
  compilation: boolean;
  synthetic_validation: string;
  runtime_verified: boolean;
  managed_execution: boolean;
  external_execution: boolean;
}

export interface Capabilities {
  sandbox: { mode: string; isolation: string | null; available: boolean; reason: string | null; runner_image: string | null };
  targets: Record<string, TargetCapability>;
  limits: Record<string, number>;
}

export interface BindingColumn {
  name: string;
  type: string;
  nullable: boolean;
}

export interface Binding {
  dataset_id: string;
  dataset_name: string;
  dataset_checksum: string;
  dataset_rows: number | null;
  dataset_bytes: number;
  source_kind: "dataset" | "schema_only";
  expected: BindingColumn[];
  actual: BindingColumn[];
  matched: string[];
  missing: string[];
  additional: string[];
  order_matches: boolean;
  types: { column: string; expected: string; actual: string; status: "compatible" | "runtime_check" | "incompatible"; message: string }[];
  findings: { severity: string; code: string; message: string }[];
  compatible: boolean;
}

export interface Approval {
  id: string;
  pipeline_id: string;
  version: number;
  target: string;
  state: "valid" | "invalid" | "revoked" | "expired";
  invalid_reasons: string[];
  spec_hash: string;
  artifact_id: string | null;
  package_sha256: string;
  compiler_version: string;
  validator_version: string;
  validation_report_id: string | null;
  report_sha256: string;
  policy_context_hash: string;
  dataset_id: string | null;
  dataset_checksum: string;
  binding: Binding;
  limits: Record<string, number>;
  failure_policy: Record<string, unknown>;
  approved_by_user_id: string | null;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  revocation_reason: string | null;
}

export interface ExecutionMetrics {
  input_rows?: number;
  output_rows?: number;
  rejected_rows?: number;
  filtered_rows?: number;
  deduplicated_rows?: number;
  rejection_basis_points?: number;
  rows_reconciled?: boolean;
  input_columns?: number;
  output_columns?: number;
  columns_removed?: string[];
  columns_renamed?: Record<string, string>;
  columns_retyped?: Record<string, string>;
  rejections?: Record<string, Record<string, number>>;
  failure_policy?: Record<string, unknown>;
  sandbox_ms?: number;
  pipeline_ms?: number;
  input_bytes?: number;
  output_bytes?: number;
  runner_image_id?: string | null;
  llm_calls?: number;
  failure?: Record<string, unknown>;
  diagnostics?: string;
  timings?: Partial<Record<"queue_ms" | "prepare_ms" | "sandbox_ms" | "pipeline_ms" | "publish_ms", number>>;
  output_null_counts?: Record<string, number>;
}

export interface Execution {
  id: string;
  pipeline_id: string;
  version: number;
  approval_id: string;
  artifact_id: string | null;
  dataset_id: string | null;
  target: string;
  backend: string;
  status: ExecutionStatus;
  terminal: boolean;
  attempts: number;
  worker_id: string | null;
  runner_image: string | null;
  created_at: string;
  enqueued_at: string | null;
  started_at: string | null;
  heartbeat_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  failure_code: string | null;
  failure_reason: string | null;
  metrics: ExecutionMetrics;
  warnings: { code: string; message: string }[];
  has_output: boolean;
  has_rejected: boolean;
  output_bytes: number | null;
  output_sha256: string | null;
  rejected_bytes: number | null;
  outputs_purged_at: string | null;
  saved_dataset_id: string | null;
  trigger?: "manual" | "scheduled" | "retry";
  schedule_id?: string | null;
  occurrence_id?: string | null;
  retry_of_execution_id?: string | null;
  next_attempt_at?: string | null;
}

export interface Page<T> {
  items: T[];
  total: number;
  offset: number;
  limit: number;
}

export interface RejectedRecord {
  input_row: number;
  step_id: string;
  column: string | null;
  reason: string;
  category: string;
  record: Record<string, unknown>;
}

export interface RejectedPage extends Page<RejectedRecord> {
  reasons: { step_id: string; reason: string; category: string; count: number }[];
  failure_policy: Record<string, unknown> | null;
}

export interface ExecutionEvent {
  at: string;
  event: string;
  detail: string;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

function post(body: unknown): { method: string; headers: Record<string, string>; body: string } {
  return { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body) };
}

const version = (pipelineId: string, v: number) => `/api/v1/pipelines/${encodeURIComponent(pipelineId)}/versions/${v}`;
const exec = (id: string) => `/api/v1/executions/${encodeURIComponent(id)}`;

export function getCapabilities(signal?: AbortSignal): Promise<Capabilities> {
  return apiRequest("/api/v1/executions/capabilities", { signal });
}

export function checkBinding(pipelineId: string, v: number, datasetId: string): Promise<Binding> {
  return apiRequest(`${version(pipelineId, v)}/binding`, post({ dataset_id: datasetId }));
}

export function resolveFinding(pipelineId: string, v: number, fingerprint: string, note: string): Promise<unknown> {
  return apiRequest(`${version(pipelineId, v)}/review-resolutions`, post({ fingerprint, note }));
}

export function listApprovals(pipelineId: string, v: number, signal?: AbortSignal): Promise<Approval[]> {
  return apiRequest(`${version(pipelineId, v)}/approvals`, { signal });
}

export function approve(pipelineId: string, v: number, target: string, datasetId: string): Promise<Approval> {
  return apiRequest(`${version(pipelineId, v)}/approvals`, {
    ...post({ target, dataset_id: datasetId, confirm: true }),
    timeoutMs: 120_000,
  });
}

export function revokeApproval(approvalId: string, reason: string): Promise<Approval> {
  return apiRequest(`/api/v1/approvals/${encodeURIComponent(approvalId)}/revoke`, post({ reason }));
}

export function startExecution(approvalId: string, idempotencyKey: string): Promise<Execution> {
  return apiRequest("/api/v1/executions", {
    method: "POST",
    headers: { ...JSON_HEADERS, "Idempotency-Key": idempotencyKey },
    body: JSON.stringify({ approval_id: approvalId }),
  });
}

export function getExecution(id: string, signal?: AbortSignal): Promise<Execution> {
  return apiRequest(exec(id), { signal });
}

export function listExecutions(pipelineId: string, signal?: AbortSignal, limit = 10): Promise<Page<Execution>> {
  return apiRequest(`/api/v1/executions?pipeline_id=${encodeURIComponent(pipelineId)}&limit=${limit}`, { signal });
}

export function cancelExecution(id: string): Promise<Execution> {
  return apiRequest(`${exec(id)}/cancel`, { method: "POST" });
}

export function getExecutionLogs(id: string, signal?: AbortSignal): Promise<Page<ExecutionEvent>> {
  return apiRequest(`${exec(id)}/logs?limit=200`, { signal });
}

export function getOutputPreview(
  id: string,
  offset = 0,
  limit = 50,
  signal?: AbortSignal,
): Promise<{ columns: string[]; rows: string[][]; offset: number; limit: number; total: number | null }> {
  return apiRequest(`${exec(id)}/output?offset=${offset}&limit=${limit}`, { signal });
}

export function getRejected(
  id: string,
  params: { offset?: number; limit?: number; reason?: string | null },
  signal?: AbortSignal,
): Promise<RejectedPage> {
  const q = new URLSearchParams({ offset: String(params.offset ?? 0), limit: String(params.limit ?? 50) });
  if (params.reason) q.set("reason", params.reason);
  return apiRequest(`${exec(id)}/rejected?${q.toString()}`, { signal });
}

export function saveAsDataset(id: string, name: string | null): Promise<{ dataset_id: string; execution_id: string }> {
  return apiRequest(`${exec(id)}/save-dataset`, post(name ? { name } : {}));
}

export async function downloadExecutionFile(id: string, what: "output" | "rejected"): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`${publicConfig.apiBaseUrl}${exec(id)}/${what}/download`, {
    credentials: "include",
    headers: sessionHeaders("GET"),
    signal: AbortSignal.timeout(120_000),
  }).catch(() => {
    throw new ApiError("The API could not be reached.", "network_error", null);
  });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    if (isErrorResponse(body)) throw toApiError(response.status, body, response.headers.get("x-request-id"));
    throw new ApiError(`Download failed (${response.status}).`, "http_error", response.status);
  }
  const match = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "");
  return { blob: await response.blob(), filename: match?.[1] ?? `execution-${id}-${what}.csv` };
}
