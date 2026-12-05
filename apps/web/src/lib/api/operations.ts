import { apiRequest } from "@/lib/api/client";
import type { Execution, ExecutionStatus, Page } from "@/lib/api/executions";

/** Mirrors app/schemas/operations.py and the operations routes (Milestone 7). */

export type Trigger = "manual" | "scheduled" | "retry";
export type ScheduleKind = "once" | "interval" | "daily" | "weekly" | "cron";
export type ScheduleState = "active" | "paused" | "blocked" | "completed" | "disabled" | "archived";
export type Severity = "info" | "warning" | "critical";
export type AlertStatus = "open" | "acknowledged" | "resolved";
export type RuleKind = "rejection_rate" | "empty_output" | "empty_input" | "volume_change" | "null_percentage";

export interface Range {
  start?: string;
  end?: string;
}

export interface Overview {
  range: { start: string; end: string };
  total: number;
  by_status: Record<string, number>;
  succeeded: number;
  succeeded_with_warnings: number;
  failed: number;
  cancelled: number;
  timed_out: number;
  queued: number;
  running: number;
  success_rate: number | null;
  success_rate_denominator: number;
  input_rows: number | null;
  input_rows_measured_runs: number;
  output_rows: number | null;
  rejected_rows: number | null;
  rejection_rate: number | null;
  duration_samples: number;
  duration_median_ms: number | null;
  duration_p95_ms: number | null;
  schedules: Record<string, number>;
  alerts: AlertCounts;
}

export interface ActivityPoint {
  start: string;
  succeeded: number;
  warnings: number;
  failed: number;
  cancelled: number;
  active: number;
}

export interface Activity {
  bucket_seconds: number;
  points: ActivityPoint[];
  truncated: boolean;
}

export interface PipelineHealth {
  pipeline_id: string;
  name: string;
  runs: number;
  succeeded: number;
  failed: number;
  success_rate: number | null;
  last_status: string | null;
  last_run_at: string | null;
}

export interface HistoryItem {
  id: string;
  pipeline_id: string;
  pipeline_name: string | null;
  version: number;
  dataset_id: string | null;
  dataset_name: string | null;
  dataset_deleted: boolean;
  trigger: Trigger;
  schedule_id: string | null;
  schedule_name: string | null;
  occurrence_id: string | null;
  scheduled_for: string | null;
  retry_of_execution_id: string | null;
  status: ExecutionStatus;
  failure_code: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  queue_ms: number | null;
  duration_ms: number | null;
  input_rows: number | null;
  output_rows: number | null;
  rejected_rows: number | null;
  failure_policy: string | null;
  attempts: number;
  requested_by_user_id: string | null;
}

export interface HistoryFilters extends Range {
  status?: ExecutionStatus[];
  pipeline_id?: string;
  dataset_id?: string;
  schedule_id?: string;
  trigger?: Trigger;
  q?: string;
  sort?: "created_at" | "finished_at" | "duration_ms" | "input_rows" | "rejected_rows" | "status";
  order?: "asc" | "desc";
  offset?: number;
  limit?: number;
}

export interface StatSummary {
  samples: number;
  median: number | null;
  p95: number | null;
}

export interface Performance {
  range: { start: string; end: string };
  runs_sampled: number;
  stages: Record<string, StatSummary>;
  throughput_rows_per_second: StatSummary;
  input_bytes: StatSummary;
  output_bytes: StatSummary;
  runs_with_infrastructure_retries: number;
  user_retries: number;
  exit_reasons: Record<string, number>;
  configured_limits: Record<string, number>;
  measured_usage: { available: boolean; note: string; peak_memory_mb: number | null; cpu_seconds: number | null };
}

export interface ComponentStatus {
  status: "ok" | "unavailable" | "unknown";
  latency_ms?: number | null;
  last_seen_seconds?: number | null;
  details?: Record<string, unknown>;
}

export interface Health {
  checked_at: string;
  database: ComponentStatus;
  queue: ComponentStatus;
  worker: ComponentStatus;
  scheduler: ComponentStatus;
  runner: ComponentStatus;
  workspace: { stale_runs: number; undispatched_runs: number; runs_waiting_for_retry: number };
}

export interface Attempt {
  id: string;
  trigger: string;
  status: ExecutionStatus;
  failure_code: string | null;
  attempts: number;
  created_at: string;
  finished_at: string | null;
  retry_of_execution_id: string | null;
}

export interface RetryEligibility {
  execution_id: string;
  eligible: boolean;
  category: "transient" | "deterministic" | "not_applicable";
  failure_code: string | null;
  explanation: string;
  reasons: string[];
  approval_reasons: string[];
  infrastructure_attempts: number;
  max_infrastructure_attempts: number;
  attempts: Attempt[];
}

// ------------------------------------------------------------------------------- schedules

export interface Timing {
  kind: ScheduleKind;
  timezone: string;
  cron_expression?: string | null;
  interval_seconds?: number | null;
  time_of_day?: string | null;
  weekdays?: string[];
  start_at?: string | null;
  end_at?: string | null;
}

export interface OccurrenceAt {
  at: string;
  beyond_approval: boolean;
}

export interface SchedulePreview {
  description: string;
  cron_expression: string | null;
  timezone: string;
  approval_expires_at: string | null;
  occurrences: OccurrenceAt[];
  covered_by_approval: number;
}

export interface Schedule {
  id: string;
  name: string;
  pipeline_id: string;
  pipeline_name: string | null;
  version: number;
  target: string;
  approval_id: string | null;
  approval_expires_at: string | null;
  approval_revoked: boolean;
  dataset_id: string | null;
  dataset_checksum: string;
  dataset_name: string | null;
  kind: ScheduleKind;
  description: string;
  cron_expression: string | null;
  interval_seconds: number | null;
  time_of_day: string | null;
  weekdays: string[];
  start_at: string | null;
  end_at: string | null;
  timezone: string;
  misfire_policy: "skip" | "run_latest";
  overlap_policy: string;
  state: ScheduleState;
  state_code: string | null;
  state_reason: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  upcoming: OccurrenceAt[];
  revision: number;
  principal_user_id: string | null;
  created_by_user_id: string | null;
  created_at: string;
  updated_at: string;
  last_execution: { id: string; status: ExecutionStatus; created_at: string } | null;
}

export interface Occurrence {
  id: string;
  schedule_id: string;
  scheduled_for: string;
  trigger: "scheduled" | "manual";
  status: "pending" | "submitted" | "skipped" | "blocked" | "missed" | "failed";
  reason_code: string | null;
  reason: string | null;
  schedule_revision: number;
  approval_id: string | null;
  attempts: number;
  created_at: string;
  resolved_at: string | null;
  execution_id: string | null;
  execution_status: ExecutionStatus | null;
}

export interface Candidates {
  schedule_id: string;
  bound_dataset_id: string | null;
  bound_dataset_name: string | null;
  candidates: {
    dataset_id: string;
    name: string;
    created_at: string;
    rows: number | null;
    compatible: boolean;
    blocking: string[];
    schema_diff: SchemaDiff;
  }[];
  note: string;
}

// ---------------------------------------------------------------------------------- alerts

export interface Alert {
  id: string;
  fingerprint: string;
  category: string;
  severity: Severity;
  status: AlertStatus;
  title: string;
  message: string;
  remediation: string;
  pipeline_id: string | null;
  schedule_id: string | null;
  execution_id: string | null;
  dataset_id: string | null;
  rule_id: string | null;
  details: Record<string, unknown>;
  occurrence_count: number;
  first_seen_at: string;
  last_seen_at: string;
  acknowledged_at: string | null;
  acknowledged_by_user_id: string | null;
  resolved_at: string | null;
  resolved_by_user_id: string | null;
  resolution_reason: string | null;
}

export interface AlertCounts {
  open: number;
  acknowledged: number;
  by_severity: Record<string, number>;
}

export interface Rule {
  id: string;
  kind: RuleKind;
  pipeline_id: string | null;
  pipeline_name: string | null;
  threshold_percent: number | null;
  column: string | null;
  min_baseline_runs: number;
  severity: Severity;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

// --------------------------------------------------------------------------- lineage, quality

export type LineageNodeType = "dataset" | "version" | "execution" | "output" | "rejected" | "schedule";

export interface LineageNode {
  id: string;
  type: LineageNodeType;
  label: string;
  status: string;
  materialized: boolean;
  created_at: string | null;
  resource_id: string | null;
  meta: Record<string, unknown>;
}

export interface LineageEdge {
  id: string;
  source: string;
  target: string;
  kind: "input" | "executes" | "produced" | "output" | "rejected" | "triggered" | "planned_from";
  planned: boolean;
}

export interface LineageGraph {
  center: string[];
  direction: string;
  depth: number;
  nodes: LineageNode[];
  edges: LineageEdge[];
  truncated: ({ node_id: string; up?: number; down?: number } & Record<string, number | string>)[];
  limited: boolean;
  max_nodes: number;
}

export interface ColumnLineage {
  pipeline_id: string;
  version: number;
  spec_hash: string;
  planned: {
    complete: boolean;
    unsupported_ops: string[];
    outputs: {
      column: string;
      source: string;
      source_type: string;
      type: string;
      transformations: { step_id: string; op: string; effect: string }[];
    }[];
    removed: { column: string; source: string; step_id: string }[];
    row_effects: { step_id: string; op: string; effect: string; columns: string[] }[];
  };
  observed: {
    execution_id: string;
    status: string;
    output_header_verified: boolean;
    output_columns: string[] | null;
    saved_dataset_id: string | null;
    saved_dataset_columns: { name: string; type: string; nullable: boolean }[] | null;
    output_null_counts: Record<string, number> | null;
  } | null;
}

export interface QualityPoint {
  execution_id: string;
  at: string;
  status: ExecutionStatus;
  pipeline_id: string;
  pipeline_name: string;
  version: number;
  series: string;
  input_rows: number | null;
  output_rows: number | null;
  rejected_rows: number | null;
  filtered_rows: number | null;
  deduplicated_rows: number | null;
  rejection_rate: number | null;
  failure_policy: string | null;
  warnings: number;
}

export interface QualityTrend {
  range: { start: string; end: string };
  points: QualityPoint[];
  series_count: number;
  mixed_series: boolean;
  top_rejection_reasons: { step_id: string; reason: string; count: number }[];
  events: { execution_id: string; at: string; kind: string; message: string }[];
}

export interface SchemaDiff {
  added: string[];
  missing: string[];
  changes: { column: string; kind: string; from: string; to: string }[];
  order_changed: boolean;
  identical: boolean;
  renames_inferred: boolean;
}

export interface SchemaChange extends SchemaDiff {
  pipeline_id: string;
  pipeline_name: string;
  execution_id: string;
  previous_execution_id: string;
  at: string;
  dataset_name: string | null;
  previous_dataset_name: string | null;
}

export interface SchemaComparison {
  dataset_id: string;
  dataset_name: string;
  against_dataset?: SchemaDiff & { id: string; name: string };
  against_plan?: SchemaDiff & {
    pipeline_id: string;
    version: number;
    compatible: boolean;
    breaking: string[];
    findings: { severity: string; code: string; message: string }[];
    note: string;
  };
}

// ----------------------------------------------------------------------------------- calls

const JSON_HEADERS = { "Content-Type": "application/json" };
const OPS = "/api/v1/operations";

function send(method: string, body?: unknown): RequestInit {
  return body === undefined ? { method } : { method, headers: JSON_HEADERS, body: JSON.stringify(body) };
}

function query(params: Record<string, unknown>): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) value.forEach((v) => q.append(key, String(v)));
    else q.set(key, String(value));
  }
  const text = q.toString();
  return text ? `?${text}` : "";
}

const id = (value: string) => encodeURIComponent(value);

export const getOverview = (r: Range, signal?: AbortSignal): Promise<Overview> =>
  apiRequest(`${OPS}/overview${query({ ...r })}`, { signal });
export const getActivity = (r: Range, signal?: AbortSignal): Promise<Activity> =>
  apiRequest(`${OPS}/activity${query({ ...r })}`, { signal });
export const getPipelineHealth = (r: Range, signal?: AbortSignal): Promise<PipelineHealth[]> =>
  apiRequest(`${OPS}/pipeline-health${query({ ...r })}`, { signal });
export const getHistory = (f: HistoryFilters, signal?: AbortSignal): Promise<Page<HistoryItem>> =>
  apiRequest(`${OPS}/executions${query({ ...f })}`, { signal });
export const getPerformance = (r: Range, signal?: AbortSignal): Promise<Performance> =>
  apiRequest(`${OPS}/performance${query({ ...r })}`, { signal });
export const getHealth = (signal?: AbortSignal): Promise<Health> => apiRequest(`${OPS}/health`, { signal });
export const getRetryEligibility = (executionId: string, signal?: AbortSignal): Promise<RetryEligibility> =>
  apiRequest(`${OPS}/executions/${id(executionId)}/retry`, { signal });
export const retryExecution = (executionId: string, idempotencyKey: string): Promise<Execution> =>
  apiRequest(`${OPS}/executions/${id(executionId)}/retry`, {
    method: "POST",
    headers: { "Idempotency-Key": idempotencyKey },
  });

export const getLineage = (
  params: { kind: string; id: string; direction?: string; depth?: number; fanout?: number },
  signal?: AbortSignal,
): Promise<LineageGraph> => apiRequest(`${OPS}/lineage${query(params)}`, { signal });
export const getColumnLineage = (
  pipelineId: string,
  version: number,
  executionId?: string,
  signal?: AbortSignal,
): Promise<ColumnLineage> =>
  apiRequest(`${OPS}/lineage/columns${query({ pipeline_id: pipelineId, version, execution_id: executionId })}`, { signal });
export const getQuality = (
  params: Range & { pipeline_id?: string; dataset_id?: string; version?: number },
  signal?: AbortSignal,
): Promise<QualityTrend> => apiRequest(`${OPS}/quality${query({ ...params })}`, { signal });
export interface SchemaChangeHistory {
  /** Consecutive pairs of runs of one pipeline that could be compared (0: not enough history). */
  comparisons: number;
  runs_observed: number;
  changes: SchemaChange[];
}

export const getSchemaChanges = (pipelineId?: string, signal?: AbortSignal): Promise<SchemaChangeHistory> =>
  apiRequest(`${OPS}/schema-changes${query({ pipeline_id: pipelineId })}`, { signal });
export const compareSchemas = (
  params: { dataset_id: string; against_dataset_id?: string; pipeline_id?: string; version?: number },
  signal?: AbortSignal,
): Promise<SchemaComparison> => apiRequest(`${OPS}/schema-compare${query(params)}`, { signal });
export const getCandidates = (scheduleId: string, signal?: AbortSignal): Promise<Candidates> =>
  apiRequest(`${OPS}/schedules/${id(scheduleId)}/candidates`, { signal });

export const previewSchedule = (
  timing: Timing & { approval_id?: string; count?: number },
  signal?: AbortSignal,
): Promise<SchedulePreview> => apiRequest("/api/v1/schedules/preview", { ...send("POST", timing), signal });
export const createSchedule = (
  body: Timing & { approval_id: string; name: string; misfire_policy: "skip" | "run_latest" },
): Promise<Schedule> => apiRequest("/api/v1/schedules", send("POST", body));
export const listSchedules = (
  params: { pipeline_id?: string; state?: ScheduleState; offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<Page<Schedule>> => apiRequest(`/api/v1/schedules${query(params)}`, { signal });
export const getSchedule = (scheduleId: string, signal?: AbortSignal): Promise<Schedule> =>
  apiRequest(`/api/v1/schedules/${id(scheduleId)}`, { signal });
export const updateSchedule = (
  scheduleId: string,
  body: { name?: string; misfire_policy?: "skip" | "run_latest"; timing?: Timing },
): Promise<Schedule> => apiRequest(`/api/v1/schedules/${id(scheduleId)}`, send("PATCH", body));
export const setScheduleState = (
  scheduleId: string,
  action: "pause" | "resume" | "disable" | "archive",
): Promise<Schedule> => apiRequest(`/api/v1/schedules/${id(scheduleId)}/state`, send("POST", { action }));
export const attachApproval = (scheduleId: string, approvalId: string): Promise<Schedule> =>
  apiRequest(`/api/v1/schedules/${id(scheduleId)}/approval`, send("POST", { approval_id: approvalId }));
export const runScheduleNow = (scheduleId: string): Promise<Occurrence> =>
  apiRequest(`/api/v1/schedules/${id(scheduleId)}/run`, send("POST"));
export const listOccurrences = (scheduleId: string, signal?: AbortSignal, limit = 25): Promise<Page<Occurrence>> =>
  apiRequest(`/api/v1/schedules/${id(scheduleId)}/occurrences${query({ limit })}`, { signal });

export const listAlerts = (
  params: {
    status?: AlertStatus | "unresolved";
    severity?: Severity;
    category?: string;
    pipeline_id?: string;
    schedule_id?: string;
    execution_id?: string;
    offset?: number;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<Page<Alert>> => apiRequest(`/api/v1/alerts${query(params)}`, { signal });
export const getAlertCounts = (signal?: AbortSignal): Promise<AlertCounts> =>
  apiRequest("/api/v1/alerts/counts", { signal });
export const acknowledgeAlert = (alertId: string): Promise<Alert> =>
  apiRequest(`/api/v1/alerts/${id(alertId)}/acknowledge`, send("POST"));
export const resolveAlert = (alertId: string, reason: string): Promise<Alert> =>
  apiRequest(`/api/v1/alerts/${id(alertId)}/resolve`, send("POST", { reason }));

export const listRules = (signal?: AbortSignal): Promise<Rule[]> => apiRequest("/api/v1/monitoring-rules", { signal });
export const createRule = (body: {
  kind: RuleKind;
  pipeline_id?: string | null;
  threshold_percent?: number | null;
  column?: string | null;
  min_baseline_runs?: number;
  severity: Severity;
}): Promise<Rule> => apiRequest("/api/v1/monitoring-rules", send("POST", body));
export const updateRule = (
  ruleId: string,
  body: { threshold_percent?: number; severity?: Severity; enabled?: boolean },
): Promise<Rule> => apiRequest(`/api/v1/monitoring-rules/${id(ruleId)}`, send("PATCH", body));
export const deleteRule = (ruleId: string): Promise<void> =>
  apiRequest(`/api/v1/monitoring-rules/${id(ruleId)}`, send("DELETE"));
