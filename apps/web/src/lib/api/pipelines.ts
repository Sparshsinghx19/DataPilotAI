import { apiRequest } from "@/lib/api/client";
import type { Effect, IntelligenceTrace, Objective, Recommendation } from "@/lib/api/intelligence";
import type { FailurePolicySummary, QualityPolicy } from "@/lib/quality";

/** Mirrors app/schemas/pipeline.py, app/pipelines/spec.py (PipelineSpec v1.1; v1.0 legacy) and
 * app/pipelines/sources.py (schema-only sources, policy notes). */
export type PlanStatus = "valid" | "invalid" | "clarification_required" | "unsupported";

/** Mirrors app/pipelines/clarify.py. */
export interface ClarificationQuestion {
  id: string;
  question: string;
  kind: "multi" | "single" | "text";
  options: { value: string; label: string; description?: string | null; effect?: Effect | null }[];
  suggested: string[];
  allow_custom: boolean;
  reason?: string | null;
  /** "intelligence": an evidence-backed recommendation decision (M4.1). */
  source: "planner" | "model" | "intelligence";
  recommendation?: Recommendation | null;
  fingerprint?: string | null;
}

export interface ClarificationAnswer {
  question_id: string;
  values: string[];
  custom?: string | null;
}
export type SourceKind = "dataset" | "schema";
export const DATA_TYPES = ["string", "integer", "decimal", "float", "boolean", "date", "timestamp"] as const;
export type DataType = (typeof DATA_TYPES)[number];

/** Aggregate statistics only (no sample values or records; min/max/mean for numeric/date). */
export interface ColumnStats {
  null_pct?: number | null;
  distinct_count?: number | null;
  min?: number | string | null;
  max?: number | string | null;
  mean?: number | null;
}

export interface SchemaColumnInput {
  name: string;
  type: DataType;
  nullable: boolean;
  description?: string | null;
  stats?: ColumnStats | null;
}

/** A manual schema or a `datapilot.schema.v1` metadata file. */
export interface SchemaSourceInput {
  format?: "datapilot.schema.v1";
  name: string;
  origin: "manual" | "metadata_file";
  description?: string | null;
  row_count?: number | null;
  columns: SchemaColumnInput[];
}

export interface PolicyNote {
  title: string;
  text: string;
}

export interface LlmContextDisclosure {
  provider: string | null;
  model: string | null;
  source_kind: SourceKind;
  source_name: string;
  row_count_sent: boolean;
  columns_sent: number;
  columns_omitted: number;
  column_fields: string[];
  policy_notes: number;
  policy_documents: "all" | "selected" | "none";
  policy_max_chars: number;
  also_sent: string[];
  never_sent: string[];
  caveat?: string;
  endpoint?: ProviderEndpoint;
  /** Recorded after a run. */
  inference_calls?: number;
  correction_calls?: number;
  prompt_sha256?: string | null;
  redacted_credentials?: number;
}

export interface ProviderEndpoint {
  scope: "local" | "private" | "external" | "none";
  host: string | null;
}

/** Model-provider disclosure, shown before any inference. */
export interface PlanningProvider {
  configured: boolean;
  provider: string | null;
  model: string | null;
  endpoint: ProviderEndpoint;
  structured_output: string;
  max_inference_attempts: number;
  max_output_tokens: number;
}

export interface ContextPreview {
  source_kind: SourceKind;
  name: string;
  row_count: number | null;
  columns: { name: string; type: string; nullable: boolean }[];
  schema_fingerprint: string;
  /** The exact dataset block the model receives. */
  dataset_context: string;
  disclosure: LlmContextDisclosure;
  /** With a requirement: the exact initial messages planning would send. */
  messages: { role: string; content: string }[] | null;
  prompt_sha256: string | null;
  policy_sources: { source_id: string; origin: "document" | "provided"; title: string }[];
}

export interface Finding {
  severity: "error" | "warning";
  code: string;
  path: string;
  message: string;
}

export interface SpecStep {
  id: string;
  op: string;
  description?: string | null;
  params: Record<string, unknown>;
}

export interface PipelineSpec {
  spec_version: string;
  metadata: {
    name: string;
    description: string;
    source_requirement: string;
    generated_by: "llm" | "user";
    tags?: string[];
    owner?: string | null;
  };
  source:
    | { type: "csv"; dataset_id: string; options: Record<string, unknown> }
    | { type: "schema_only"; schema_name: string; origin: "manual" | "metadata_file" };
  schema: { columns: { name: string; type: string; nullable: boolean }[] };
  steps: SpecStep[];
  output:
    | { type: "managed_dataset"; dataset_name: string; format: string }
    | { type: "postgres"; connection_id: string; schema: string; table: string; mode: string };
  /** v1.1: failure policy; v1.0 (historical versions): max_rejected_ratio. */
  quality: QualityPolicy | { max_rejected_ratio: number; rejected_rows_output: boolean };
  execution: Record<string, unknown>;
  policy_references: PolicyCitation[];
  assumptions: string[];
  warnings: string[];
}

export interface PolicyCitation {
  source_id: string;
  /** "document": indexed document chunk (S#); "provided": a policy note from the request (P#). */
  origin?: "document" | "provided";
  document_id: string | null;
  document_name: string;
  chunk_id: string | null;
  page_number: number | null;
  section: string | null;
  excerpt: string;
  requirement: string;
  applied_in_steps: string[];
}

export interface PlanningCall {
  attempt: number;
  purpose: "plan" | "correction";
  model: string;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  latency_ms: number;
}

export interface PlanningTrace {
  nodes?: string[];
  inference_calls?: number;
  calls?: PlanningCall[];
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  policy_sources?: number;
  policy_sources_sent?: { source_id: string; origin: "document" | "provided"; title: string; chars: number }[];
  /** Planner graph wall time (ms). */
  duration_ms?: number;
  /** Measured model-call time (ms); 0 when no call was made. */
  inference_ms?: number;
  /** Backend-measured timings (ms); null = step not performed. */
  timings?: {
    total_ms: number;
    analysis_ms: number | null;
    planning_ms: number | null;
    inference_ms: number | null;
  };
  failure_policy?: { requested: QualityPolicy | null; applied: Record<string, unknown> | null };
  model?: string;
  llm_context?: LlmContextDisclosure;
  prompt_sha256?: string;
  mandatory_baseline_version?: number | null;
  think?: boolean | null;
  context_tokens?: number;
  estimated_prompt_tokens?: number;
  deterministic?: boolean;
  stop_reason?: "repeated_identical_output" | "attempts_exhausted" | null;
  unsupported_reasons?: string[];
  redacted_credentials?: number;
  intelligence?: IntelligenceTrace | null;
  decisions?: { title?: string; decision?: string; source?: string; recommendation_id?: string }[];
  coverage?: {
    accepted: number;
    retained: number;
    rejected: number;
    violations: string[];
    represented: boolean;
    corrected: string[];
  } | null;
}

export interface PipelineSummary {
  id: string;
  name: string;
  source_kind: SourceKind;
  dataset_id: string | null;
  latest_version: number;
  latest_status: PlanStatus | null;
  created_at: string;
  updated_at: string;
}

export interface PipelineVersion {
  id: string;
  pipeline_id: string;
  version: number;
  status: PlanStatus;
  requirement: string;
  revision_instruction: string | null;
  source_kind: SourceKind;
  dataset_id: string | null;
  dataset_snapshot: {
    kind?: SourceKind;
    dataset_id: string | null;
    name: string;
    origin?: "manual" | "metadata_file";
    row_count: number | null;
    columns: { name: string; type: string; nullable: boolean }[];
  };
  schema_fingerprint: string;
  document_ids: string[];
  policy_notes: PolicyNote[];
  /** Valid: the validated spec. Invalid: the rejected draft (never executable). */
  spec: Record<string, unknown> | null;
  spec_hash: string | null;
  findings: Finding[];
  policy_citations: PolicyCitation[];
  clarification_questions: ClarificationQuestion[];
  clarification_answers?: ClarificationAnswer[];
  planning: PlanningTrace;
  /** A revision removed/weakened a policy-backed constraint; must be reviewed before approval. */
  requires_review?: boolean;
  /** Valid versions: configured failure policy and exact limit for a known profiled row count. */
  failure_policy?: FailurePolicySummary | null;
  created_by_user_id: string | null;
  created_at: string;
}

export interface PlanResponse {
  pipeline: PipelineSummary;
  version: PipelineVersion;
}

/** Planning can take a few minutes on a local model (several bounded inference attempts). */
const PLAN_TIMEOUT_MS = 330_000;
const JSON_HEADERS = { "Content-Type": "application/json" } as const;

/** Exactly one of `dataset_id` / `schema_source`. */
export interface SourceChoice {
  dataset_id?: string | null;
  schema_source?: SchemaSourceInput | null;
  document_ids?: string[] | null;
  use_policies: boolean;
  policy_notes?: PolicyNote[];
}

export function getPlanningProvider(signal?: AbortSignal): Promise<PlanningProvider> {
  return apiRequest<PlanningProvider>("/api/v1/pipelines/planning-provider", { signal });
}

export function previewContext(
  body: SourceChoice & { requirement?: string },
  signal?: AbortSignal,
): Promise<ContextPreview> {
  return apiRequest<ContextPreview>("/api/v1/pipelines/context-preview", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
    signal,
  });
}

export function planPipeline(
  body: SourceChoice & {
    requirement: string;
    objective?: Objective;
    target_column?: string;
    failure_policy?: QualityPolicy;
  },
): Promise<PlanResponse> {
  return apiRequest<PlanResponse>("/api/v1/pipelines/plan", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
    timeoutMs: PLAN_TIMEOUT_MS,
  });
}

export function revisePipeline(
  pipelineId: string,
  body: {
    base_version: number;
    instruction?: string;
    answers?: ClarificationAnswer[];
    use_policies: boolean;
    schema_source?: SchemaSourceInput;
    policy_notes?: PolicyNote[];
    failure_policy?: QualityPolicy;
  },
): Promise<PlanResponse> {
  return apiRequest<PlanResponse>(`/api/v1/pipelines/${encodeURIComponent(pipelineId)}/versions`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
    timeoutMs: PLAN_TIMEOUT_MS,
  });
}

export function listPipelines(signal?: AbortSignal): Promise<{ items: PipelineSummary[]; total: number }> {
  return apiRequest("/api/v1/pipelines?limit=100", { signal });
}

export function listVersions(
  pipelineId: string,
  signal?: AbortSignal,
): Promise<{ items: PipelineVersion[]; total: number }> {
  return apiRequest(`/api/v1/pipelines/${encodeURIComponent(pipelineId)}/versions`, { signal });
}
