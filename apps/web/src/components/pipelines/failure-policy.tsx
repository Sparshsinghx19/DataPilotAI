"use client";

import { useState } from "react";
import { Loader2, ShieldCheck } from "lucide-react";

import { ValidationErrors } from "@/components/pipelines/source-inputs";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { revisePipeline, type PipelineVersion, type PlanResponse } from "@/lib/api/pipelines";
import {
  FAILURE_POLICIES,
  parsePercent,
  percentText,
  policyExplanation,
  policyInfo,
  rejectionLimit,
  type FailurePolicyMode,
  type FailurePolicySummary,
  type QualityPolicy,
} from "@/lib/quality";
import { cn } from "@/lib/utils";

export interface PolicyDraft {
  mode: FailurePolicyMode;
  percent: string;
}

export const DEFAULT_POLICY: PolicyDraft = { mode: "reject_and_continue", percent: "5" };

/** The request body for a draft, or null when the threshold is invalid. */
export function toQualityPolicy(draft: PolicyDraft): QualityPolicy | null {
  if (!policyInfo(draft.mode)?.threshold) return { failure_policy: draft.mode };
  const bp = parsePercent(draft.percent);
  if (bp == null) return null;
  return { failure_policy: draft.mode, rejection_threshold_percent: bp / 100 };
}

const selectClass = "field-select";

/**
 * Policy selector. `rows`: the profiled row count of a registered dataset, or null for
 * schema-only sources (exact counts are decided from each run's actual input).
 */
export function FailurePolicyFields({
  value,
  onChange,
  rows,
  idPrefix = "policy",
  bare = false,
}: {
  value: PolicyDraft;
  onChange: (value: PolicyDraft) => void;
  rows: number | null;
  idPrefix?: string;
  /** Inside a titled form section: no frame, and the legend is for assistive technology only. */
  bare?: boolean;
}) {
  const info = policyInfo(value.mode);
  const bp = info?.threshold ? parsePercent(value.percent) : null;
  const invalid = Boolean(info?.threshold) && bp == null;
  return (
    <fieldset
      className={cn("min-w-0 space-y-3", !bare && "rounded-xl border p-4")}
      aria-describedby={`${idPrefix}-explain`}
    >
      <legend className={cn("flex items-center gap-1.5 px-1 text-sm font-medium", bare && "sr-only")}>
        <ShieldCheck className="size-4" aria-hidden /> Data quality &amp; failure policy
      </legend>
      <div className="grid gap-4 sm:grid-cols-[1fr_11rem]">
        <div className="space-y-1.5">
          <Label htmlFor={`${idPrefix}-mode`}>Pipeline failure policy</Label>
          <select
            id={`${idPrefix}-mode`}
            value={value.mode}
            onChange={(e) => onChange({ ...value, mode: e.target.value as FailurePolicyMode })}
            className={selectClass}
          >
            {FAILURE_POLICIES.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
          <p className="text-muted-foreground text-xs">{info?.description}</p>
        </div>
        {info?.threshold ? (
          <div className="space-y-1.5">
            <Label htmlFor={`${idPrefix}-pct`}>Rejection threshold (%)</Label>
            <Input
              id={`${idPrefix}-pct`}
              inputMode="decimal"
              value={value.percent}
              aria-invalid={invalid}
              onChange={(e) => onChange({ ...value, percent: e.target.value })}
            />
            {invalid ? (
              <p className="text-destructive text-xs">0–100, at most two decimals.</p>
            ) : null}
          </div>
        ) : null}
      </div>
      <PolicyFacts mode={value.mode} bp={bp} rows={rows} id={`${idPrefix}-explain`} />
    </fieldset>
  );
}

function PolicyFacts({
  mode,
  bp,
  rows,
  id,
  summary,
}: {
  mode: string;
  bp: number | null;
  rows: number | null;
  id?: string;
  /** Backend summary of a saved version; required for spec 1.0 (legacy ratio) counts. */
  summary?: FailurePolicySummary | null;
}) {
  const legacy = mode === "legacy_max_ratio";
  const threshold = legacy || mode === "reject_and_warn" || mode === "reject_and_fail_above_threshold";
  // Spec 1.0 counts come from the backend (legacy float comparison), never from bp arithmetic.
  const limit = legacy
    ? (summary?.rejection_limit ?? null)
    : threshold && bp != null && rows != null
      ? rejectionLimit(rows, bp)
      : null;
  const thresholdText = legacy
    ? bp != null
      ? `${percentText(bp)}%`
      : summary?.threshold_ratio != null
        ? `${(summary.threshold_ratio * 100).toPrecision(6).replace(/\.?0+$/, "")}%`
        : "Recorded ratio"
    : bp != null
      ? `${percentText(bp)}%`
      : "?";
  return (
    <div id={id} className="space-y-3 text-[13px] leading-relaxed">
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="bg-muted/40 rounded-lg border px-3 py-2.5">
          <dt className="text-muted-foreground text-xs">Input records</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums">
            {rows != null ? rows.toLocaleString() : "Unknown until runtime"}
          </dd>
        </div>
        <div className="bg-muted/40 rounded-lg border px-3 py-2.5">
          <dt className="text-muted-foreground text-xs">Configured threshold</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums">
            {threshold && (legacy || bp != null) ? thresholdText : "No rejection limit"}
          </dd>
        </div>
        <div className="bg-muted/40 rounded-lg border px-3 py-2.5">
          <dt className="text-muted-foreground text-xs">Permitted rejected rows</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums">
            {limit != null ? limit.toLocaleString() : threshold ? "Computed at runtime" : "—"}
          </dd>
        </div>
        <div className="bg-muted/40 rounded-lg border px-3 py-2.5">
          <dt className="text-muted-foreground text-xs">
            {mode === "reject_and_warn" ? "Warning at" : "Failure at"}
          </dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums">
            {mode === "strict"
              ? "1 rejected row"
              : limit != null && rows != null
                ? limit < rows
                  ? `${(limit + 1).toLocaleString()} rejected rows`
                  : "Cannot be exceeded"
                : threshold
                  ? `> ${thresholdText} of rows`
                  : "Never (rejection rate)"}
          </dd>
        </div>
      </dl>
      <p className="text-muted-foreground">{policyExplanation(mode, bp, rows)}</p>
      <p className="text-muted-foreground">
        {rows != null
          ? "Counts use the currently profiled dataset; a run on different input recalculates them from its actual row count. "
          : ""}
        These are configured limits, not a prediction of invalid rows. Actual rejected counts are
        reported by each managed execution in the Execution section. An empty input or a run that rejects every row is
        reported with a warning, never as an ordinary success.
      </p>
    </div>
  );
}

/** The applied policy of a version, with a deterministic policy-only revision. */
export function FailurePolicySection({
  version,
  onRevised,
}: {
  version: PipelineVersion;
  onRevised?: (result: PlanResponse) => void;
}) {
  const summary = version.failure_policy;
  const quality = (version.spec?.quality ?? {}) as Partial<QualityPolicy> & { max_rejected_ratio?: number };
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<PolicyDraft>(() => ({
    mode: (quality.failure_policy as FailurePolicyMode | undefined) ?? "reject_and_continue",
    percent:
      quality.rejection_threshold_percent != null ? String(quality.rejection_threshold_percent) : "5",
  }));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  if (!summary) return null;
  const rows = summary.rows_basis;

  async function save() {
    const policy = toQualityPolicy(draft);
    if (!policy || !onRevised) return;
    setSaving(true);
    setError(null);
    try {
      onRevised(
        await revisePipeline(version.pipeline_id, {
          base_version: version.version,
          failure_policy: policy,
          use_policies: true,
        }),
      );
      setEditing(false);
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label="Data quality and failure policy" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          <span className="font-medium">{summary.label}</span>
          {summary.threshold_basis_points != null && summary.mode !== "legacy_max_ratio"
            ? ` — ${percentText(summary.threshold_basis_points)}%`
            : ""}
          {summary.mode === "legacy_max_ratio" && quality.max_rejected_ratio != null
            ? ` — fails above ${(quality.max_rejected_ratio * 100).toFixed(2)}% rejected (spec ${version.spec?.spec_version as string})`
            : ""}
        </p>
        {onRevised && version.status === "valid" && !editing ? (
          <Button type="button" variant="outline" size="sm" onClick={() => setEditing(true)}>
            Change policy
          </Button>
        ) : null}
      </div>
      {editing ? (
        <div className="space-y-2">
          <FailurePolicyFields value={draft} onChange={setDraft} rows={rows} idPrefix={`policy-v${version.version}`} />
          <p className="text-muted-foreground text-xs">
            Saving creates version {version.version + 1} with only the failure policy changed (no model call). A
            policy-backed stricter policy is never replaced by a more permissive one.
          </p>
          {error ? <ValidationErrors error={error} fallback="Could not change the policy." /> : null}
          <div className="flex gap-2">
            <Button type="button" size="sm" onClick={save} disabled={saving || !toQualityPolicy(draft)}>
              {saving ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
              Save as new version
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <PolicyFacts mode={summary.mode} bp={summary.threshold_basis_points} rows={rows} summary={summary} />
      )}
    </section>
  );
}
