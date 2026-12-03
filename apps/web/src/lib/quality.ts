/**
 * Pipeline-level failure policy arithmetic. Mirrors app/pipelines/quality.py and the compiled
 * runtimes exactly: thresholds are integer basis points (0.01 %), the permitted rejected-row
 * count is floor(rows * bp / 10000) and the threshold is exceeded when
 * rejected * 10000 > rows * bp. BigInt keeps it exact for any row count.
 */

export const FAILURE_POLICIES = [
  {
    value: "reject_and_continue",
    label: "Reject and continue",
    description: "Invalid rows are rejected; valid rows are processed whatever the rejection rate.",
    threshold: false,
  },
  {
    value: "reject_and_warn",
    label: "Reject and warn",
    description: "Invalid rows are rejected; above the threshold the run completes with a data quality warning.",
    threshold: true,
  },
  {
    value: "reject_and_fail_above_threshold",
    label: "Reject and fail above threshold",
    description: "Invalid rows are rejected; above the threshold the run fails and nothing is published.",
    threshold: true,
  },
  {
    value: "strict",
    label: "Strict validation",
    description: "Any validation violation fails the run. Filtering and deduplication are not violations.",
    threshold: false,
  },
] as const;

export type FailurePolicyMode = (typeof FAILURE_POLICIES)[number]["value"];

/** Spec 1.1 quality section (request body `failure_policy`). */
export interface QualityPolicy {
  failure_policy: FailurePolicyMode;
  rejection_threshold_percent?: number | null;
  rejected_rows_output?: boolean;
}

/** Backend-computed summary on valid versions (`PipelineVersion.failure_policy`). */
export interface FailurePolicySummary {
  mode: FailurePolicyMode | "legacy_max_ratio";
  label: string;
  threshold_basis_points: number | null;
  /** Spec 1.0 only: the recorded max_rejected_ratio (counts come from the backend, which
   * mirrors the legacy runtime comparison rejected / rows > ratio). */
  threshold_ratio?: number | null;
  rows_basis: number | null;
  rejection_limit: number | null;
  triggered_at: number | null;
}

export function policyInfo(mode: string) {
  return FAILURE_POLICIES.find((p) => p.value === mode);
}

/** "5.25" -> 525; null when not a 0-100 number with at most two decimals. */
export function parsePercent(text: string): number | null {
  const match = /^\s*(\d{1,3})(?:\.(\d{1,2}))?\s*$/.exec(text);
  if (!match) return null;
  const bp = Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0") || "0");
  return bp <= 10000 ? bp : null;
}

export function percentText(bp: number): string {
  const whole = Math.trunc(bp / 100);
  const frac = bp % 100;
  return frac ? `${whole}.${String(frac).padStart(2, "0").replace(/0$/, "")}` : String(whole);
}

export function rejectionLimit(rows: number, bp: number): number {
  return Number((BigInt(rows) * BigInt(bp)) / BigInt(10000));
}

export function thresholdExceeded(rejected: number, rows: number, bp: number): boolean {
  return BigInt(rejected) * BigInt(10000) > BigInt(rows) * BigInt(bp);
}

/** Plain-language outcome of a policy for a known row count (configured behaviour only). */
export function policyExplanation(mode: string, bp: number | null, rows: number | null): string {
  if (mode === "reject_and_continue") {
    return "No rejection limit: invalid rows are rejected and every valid row is processed.";
  }
  if (mode === "strict") {
    return "Any rejected row fails the run; nothing is published. Rows removed by filters or deduplication do not count.";
  }
  if (mode === "legacy_max_ratio") {
    return "Historical spec 1.0 behaviour: the run fails when the rejected share exceeds the recorded ratio.";
  }
  if (bp == null) return "";
  const pct = percentText(bp);
  const action = mode === "reject_and_warn" ? "completes with a data quality warning" : "fails and publishes nothing";
  if (rows == null) {
    return `Threshold ${pct}% of the actual input rows; the exact count is computed from each run's input. Above it the run ${action}.`;
  }
  const limit = rejectionLimit(rows, bp);
  if (limit >= rows) {
    return `Threshold ${pct}% of ${rows.toLocaleString()} rows = ${limit.toLocaleString()} rows: it cannot be exceeded.`;
  }
  return `Threshold ${pct}% of ${rows.toLocaleString()} rows = ${limit.toLocaleString()} rejected rows (rounded down). ${(limit + 1).toLocaleString()} or more rejected rows: the run ${action}.`;
}
