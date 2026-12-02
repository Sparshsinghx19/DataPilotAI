import { apiRequest } from "@/lib/api/client";
import type { SchemaSourceInput } from "@/lib/api/pipelines";

/** Mirrors app/intelligence/models.py (M4.1 data intelligence). Aggregates only: reports never
 * contain record values. */
export type EvidenceBasis = "record_verified" | "statistical" | "metadata" | "name_heuristic";
export type Level = "high" | "medium" | "low";
export type Objective =
  | "general_cleaning"
  | "sales_analysis"
  | "forecasting"
  | "reporting"
  | "ml_features"
  | "custom";

export const OBJECTIVES: { value: Objective; label: string }[] = [
  { value: "general_cleaning", label: "General data cleaning" },
  { value: "sales_analysis", label: "Sales and revenue analysis" },
  { value: "forecasting", label: "Forecasting" },
  { value: "reporting", label: "Reporting and BI" },
  { value: "ml_features", label: "ML feature preparation" },
  { value: "custom", label: "Other (described in the requirement)" },
];

export const BASIS_LABELS: Record<EvidenceBasis, string> = {
  record_verified: "Checked against records",
  statistical: "Statistical association",
  metadata: "Declared metadata only",
  name_heuristic: "Column names only (unverified)",
};

export interface Coverage {
  method: "all_rows" | "systematic_sample" | "partial_scan" | "metadata" | "names_only";
  rows_total: number | null;
  rows_analyzed: number;
  sampled: boolean;
}

export interface DataFinding {
  id: string;
  kind: string;
  title: string;
  columns: string[];
  related: string[];
  basis: EvidenceBasis;
  severity: "info" | "low" | "medium" | "high";
  confidence: Level;
  evidence: { label: string; value: string | number | boolean | null }[];
  coverage: Coverage;
  limitations: string[];
  suggested_action: string;
}

export interface ColumnProfile {
  name: string;
  type: string;
  semantic: string | null;
  semantic_basis: EvidenceBasis | null;
  null_pct: number | null;
  distinct: number | null;
}

export interface IntelligenceReport {
  analysis_version: string;
  source_kind: "dataset" | "schema";
  source_name: string;
  rows_total: number | null;
  rows_analyzed: number;
  sampled: boolean;
  sampling: string;
  complete: boolean;
  incomplete: string[];
  budget: Record<string, number>;
  resources: { duration_ms?: number; candidate_checks?: number };
  completeness_pct: number | null;
  columns: ColumnProfile[];
  findings: DataFinding[];
}

export interface Effect {
  steps: { id: string; op: string; params: Record<string, unknown> }[];
  drop_columns: string[];
}

export interface RecommendationOption {
  value: string;
  label: string;
  description?: string | null;
  effect?: Effect | null;
}

export interface Recommendation {
  id: string;
  kind: "transformation" | "advisory";
  title: string;
  finding_ids: string[];
  columns: string[];
  discovered: string;
  why: string;
  evidence: string[];
  action: string;
  impact: string;
  information_loss: string | null;
  requires_approval: boolean;
  consequences: string[];
  supported: boolean;
  unsupported_reason: string | null;
  priority: number;
  relevance: Level;
  basis: EvidenceBasis;
  confidence: Level;
  limitations: string[];
  schema_change: { removed?: string[]; type_changes?: Record<string, string> };
  options: RecommendationOption[];
}

export interface IntelligenceResponse {
  objective: Objective;
  objective_source: "explicit" | "inferred" | "default";
  target_column: string | null;
  recommendations: Recommendation[];
  report: IntelligenceReport;
  cached: boolean;
}

/** Trace summary stored with a planning version (planning.intelligence). */
export interface IntelligenceTrace {
  available: boolean;
  reason?: string;
  evidence?: "records" | "metadata_only";
  rows_total?: number | null;
  rows_analyzed?: number;
  sampled?: boolean;
  complete?: boolean;
  incomplete?: string[];
  objective?: Objective;
  objective_source?: string;
  target_column?: string | null;
  findings?: number;
  asked?: boolean;
  recommendations?: Pick<
    Recommendation,
    "id" | "title" | "kind" | "supported" | "unsupported_reason" | "requires_approval" | "priority" | "basis" | "confidence"
  >[];
  sent_to_model?: string;
}

export function getDatasetIntelligence(
  datasetId: string,
  objective?: Objective,
  signal?: AbortSignal,
): Promise<IntelligenceResponse> {
  const qs = objective ? `?objective=${objective}` : "";
  return apiRequest<IntelligenceResponse>(`/api/v1/datasets/${datasetId}/intelligence${qs}`, { signal });
}

export function getRecommendations(
  body: {
    dataset_id?: string;
    schema_source?: SchemaSourceInput;
    requirement?: string;
    objective?: Objective;
    target_column?: string;
  },
  signal?: AbortSignal,
): Promise<IntelligenceResponse> {
  return apiRequest<IntelligenceResponse>("/api/v1/pipelines/recommendations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}
