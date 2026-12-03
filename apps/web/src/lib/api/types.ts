/**
 * TypeScript mirrors of the backend API schemas (apps/api/app/schemas).
 * Keep in sync with the Pydantic models; see docs/api-specification.md.
 */

export interface ErrorDetail {
  field: string | null;
  message: string;
  type: string | null;
}

export interface ErrorResponse {
  error: {
    code: string;
    message: string;
    request_id: string | null;
    details: ErrorDetail[];
  };
}

export interface LivenessResponse {
  status: "ok";
  service: string;
  version: string;
}

export interface DependencyStatus {
  status: "ok" | "error";
  latency_ms: number;
  error: "timeout" | "unavailable" | null;
}

export interface ReadinessResponse {
  status: "ready" | "not_ready";
  checks: Record<string, DependencyStatus>;
}

export interface Dataset {
  id: string;
  name: string;
  original_filename: string;
  file_extension: string;
  content_type: string;
  file_size_bytes: number;
  checksum_sha256: string;
  row_count: number | null;
  column_count: number | null;
  /** M6: the pipeline execution this dataset was saved from (null for uploads). */
  source_execution_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface DatasetListResponse {
  items: Dataset[];
  total: number;
  limit: number;
  offset: number;
}

export interface DatasetSchemaColumn {
  name: string;
  inferred_type: string;
  nullable: boolean;
  sample_values: unknown[];
}

export interface DatasetSchemaResponse {
  dataset_id: string;
  columns: DatasetSchemaColumn[];
  total_columns: number;
}

export interface DatasetQualityResponse {
  dataset_id: string;
  row_count: number;
  column_count: number;
  duplicate_row_count: number;
  null_percentages: Record<string, number>;
  distinct_counts: Record<string, number>;
  coercion_errors: Record<string, number>;
}

export interface DatasetPreviewResponse {
  dataset_id: string;
  columns: string[];
  rows: Record<string, unknown>[];
  total_rows: number;
  preview_limit: number;
}

