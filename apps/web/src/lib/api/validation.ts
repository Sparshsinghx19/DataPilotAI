import { ApiError, apiRequest } from "@/lib/api/client";

/** Mirrors app/schemas/validation.py and the report built by app/validation/engine.py (M5). */
export type ValidationOutcome =
  | "ready_for_approval"
  | "review_required"
  | "validation_failed"
  | "insufficient_evidence"
  | "unsupported";

export type CoverageStatus =
  | "satisfied"
  | "partially_satisfied"
  | "violated"
  | "ambiguous"
  | "unsupported"
  | "not_verifiable";

export interface Constraint {
  id: string;
  kind: string;
  columns: string[];
  params: Record<string, unknown>;
  text: string;
  source: string;
  source_ref: string | null;
  modality: string;
  ambiguity: string | null;
}

export interface CoverageItem {
  constraint: Constraint;
  status: CoverageStatus;
  evidence: string[];
  message: string;
  code: string | null;
  suggestion: string | null;
}

export interface ValidationIssue {
  layer: string;
  severity: "blocking" | "review" | "warning" | "info";
  code: string;
  message: string;
  path: string | null;
  evidence: Record<string, unknown>;
  suggestion: string | null;
  /** M6: stable id of the finding; `resolvable` review findings can be confirmed by a reviewer. */
  fingerprint?: string;
  resolvable?: boolean;
}

export interface SyntheticRun {
  target: string;
  status: "passed" | "failed" | "unavailable" | "compile_only" | "skipped";
  detail: string;
  duration_ms: number | null;
  fixtures: { fixture: string; purpose?: string; passed: boolean | null; problems: string[]; rows?: number }[];
}

export interface ValidationReport {
  outcome: ValidationOutcome;
  checks: Record<string, boolean>;
  summary: {
    blocking: number;
    review: number;
    warnings: number;
    requirements: Record<string, number>;
    policies: Record<string, number>;
  };
  requirements: CoverageItem[];
  policies: CoverageItem[];
  issues: ValidationIssue[];
  synthetic: { fixtures: { name: string; purpose: string; rows: number }[]; runs: SyntheticRun[]; oracle: string };
  targets: Record<string, { compatible: boolean; problems: string[] }>;
  impact: Record<string, unknown> & {
    evidence: "records" | "schema_only";
    evidence_note: string | null;
    columns: { input: number; output: number; removed: string[]; renamed: Record<string, string>; retyped: { column: string; from: string; to: string }[] };
    potential_rejection: { step: string; basis: string; estimate: string | null }[];
    intentional_removal: { step: string; kind: string; basis: string }[];
    information_loss: { step: string; detail: string; basis: string }[];
    actual_results: string;
  };
  artifacts?: { target: string; compiler_version: string; package_sha256: string; covered: boolean }[];
  metrics: { duration_ms: number; model_calls: number; inference_tokens: number };
  limitations: string[];
}

export interface ValidationResponse {
  id: string;
  pipeline_id: string;
  version: number;
  outcome: ValidationOutcome;
  ready: boolean;
  stale: boolean;
  stale_reasons: string[];
  cached: boolean;
  spec_hash: string;
  validator_version: string;
  compiler_version: string;
  created_at: string;
  report: ValidationReport;
}

export interface ValidationHistoryItem {
  id: string;
  version: number;
  outcome: ValidationOutcome;
  created_at: string;
  stale: boolean;
}

const base = (pipelineId: string) => `/api/v1/pipelines/${encodeURIComponent(pipelineId)}`;

export function validateVersion(pipelineId: string, version: number, refresh = false): Promise<ValidationResponse> {
  return apiRequest<ValidationResponse>(`${base(pipelineId)}/versions/${version}/validation${refresh ? "?refresh=true" : ""}`, {
    method: "POST",
    timeoutMs: 180_000,
  });
}

/** The latest report, or null when the version was never validated. */
export async function getValidation(pipelineId: string, version: number, signal?: AbortSignal): Promise<ValidationResponse | null> {
  try {
    return await apiRequest<ValidationResponse>(`${base(pipelineId)}/versions/${version}/validation`, { signal });
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }
}

export function listValidations(pipelineId: string, signal?: AbortSignal): Promise<{ items: ValidationHistoryItem[] }> {
  return apiRequest(`${base(pipelineId)}/validations`, { signal });
}

/** Counts that explain what a report still needs. Only `resolvable` review findings can be
 * confirmed by a reviewer; every other review finding and every blocking issue needs a
 * specification revision. Display only: the API enforces the gate. */
export interface FindingBreakdown {
  blocking: number;
  review: number;
  confirmable: number;
  needsRevision: number;
}

export function findingBreakdown(issues: ValidationIssue[] | undefined | null): FindingBreakdown {
  const list = issues ?? [];
  const review = list.filter((i) => i.severity === "review");
  const confirmable = review.filter((i) => i.resolvable).length;
  return {
    blocking: list.filter((i) => i.severity === "blocking").length,
    review: review.length,
    confirmable,
    needsRevision: review.length - confirmable,
  };
}

export function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}
