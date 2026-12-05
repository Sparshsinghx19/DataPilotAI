/** Presentation helpers for operational values. Missing measurements always render as "—". */

export const DASH = "—";

export function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  if (value < 1_000) return `${Math.round(value)} ms`;
  const s = value / 1_000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  const m = Math.floor(s / 60);
  const rest = Math.round(s % 60);
  if (m < 60) return `${m}m ${rest}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export function pct(ratio: number | null | undefined, digits = 1): string {
  if (ratio === null || ratio === undefined) return DASH;
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function count(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  return new Intl.NumberFormat().format(value);
}

export function bytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  if (value < 1024) return `${Math.round(value)} B`;
  const units = ["KB", "MB", "GB"];
  let v = value / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(v >= 10 ? 0 : 1)} ${units[i]}`;
}

export function when(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone }).format(d);
}

export function relative(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  const diff = (d.getTime() - now.getTime()) / 1000;
  const abs = Math.abs(diff);
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  if (abs < 60) return rtf.format(Math.round(diff), "second");
  if (abs < 3_600) return rtf.format(Math.round(diff / 60), "minute");
  if (abs < 86_400) return rtf.format(Math.round(diff / 3_600), "hour");
  return rtf.format(Math.round(diff / 86_400), "day");
}

export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : DASH;
}

/**
 * A pipeline's label in a selector. Pipelines may share a name, so a shared name gets its latest
 * version, creation date and short id; a unique name stays short.
 */
export function pipelineLabel(
  p: { id: string; name: string; latest_version: number; created_at: string },
  all: readonly { name: string }[],
): string {
  const shared = all.filter((x) => x.name === p.name).length > 1;
  if (!shared) return p.name;
  const created = new Date(p.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  return `${p.name} · v${p.latest_version} · ${created} · ${shortId(p.id)}`;
}

export type RangeKey = "24h" | "7d" | "30d" | "90d";

export const RANGES: { key: RangeKey; label: string; hours: number }[] = [
  { key: "24h", label: "Last 24 hours", hours: 24 },
  { key: "7d", label: "Last 7 days", hours: 24 * 7 },
  { key: "30d", label: "Last 30 days", hours: 24 * 30 },
  { key: "90d", label: "Last 90 days", hours: 24 * 90 },
];

export function rangeFor(key: RangeKey, now: Date = new Date()): { start: string; end: string } {
  const hours = RANGES.find((r) => r.key === key)?.hours ?? 24 * 7;
  return { start: new Date(now.getTime() - hours * 3_600_000).toISOString(), end: now.toISOString() };
}

export const FAILURE_LABELS: Record<string, string> = {
  approval_invalid: "Approval no longer valid",
  infrastructure_unavailable: "Infrastructure unavailable",
  internal_error: "Internal error",
  sandbox_error: "Sandbox error",
  input_integrity_error: "Input changed since approval",
  input_too_large: "Input over approved limit",
  input_rejected: "Input could not be read",
  failure_policy_triggered: "Failure policy stopped the run",
  pipeline_failed: "Pipeline failed",
  pipeline_crashed: "Pipeline crashed",
  review_required: "Review required",
  output_contract_violation: "Output contract violated",
  output_too_large: "Output over approved limit",
  output_missing: "No output produced",
  storage_quota_exceeded: "Storage quota exceeded",
  timeout: "Timed out",
  out_of_memory: "Out of memory",
};

export function failureLabel(code: string | null | undefined): string {
  if (!code) return DASH;
  return FAILURE_LABELS[code] ?? code.replaceAll("_", " ");
}
