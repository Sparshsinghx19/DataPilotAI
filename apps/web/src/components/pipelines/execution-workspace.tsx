"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Ban,
  CheckCircle2,
  Circle,
  Download,
  Loader2,
  Play,
  RefreshCw,
  Save,
  ShieldCheck,
  ShieldOff,
  XCircle,
} from "lucide-react";

import { SchedulePanel } from "@/components/operations/schedule-panel";
import { ValidationErrors } from "@/components/pipelines/source-inputs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { saveBlob } from "@/lib/api/artifacts";
import { listDatasets } from "@/lib/api/datasets";
import {
  approve,
  cancelExecution,
  checkBinding,
  downloadExecutionFile,
  getCapabilities,
  getExecution,
  getExecutionLogs,
  getOutputPreview,
  getRejected,
  listApprovals,
  listExecutions,
  revokeApproval,
  saveAsDataset,
  startExecution,
  TERMINAL,
  type Approval,
  type Binding,
  type Capabilities,
  type Execution,
  type ExecutionEvent,
  type ExecutionStatus,
  type RejectedPage,
} from "@/lib/api/executions";
import type { Dataset } from "@/lib/api/types";
import { findingBreakdown, getValidation, plural, type ValidationResponse } from "@/lib/api/validation";
import { percentText, type FailurePolicySummary } from "@/lib/quality";
import { cn } from "@/lib/utils";

export const STATUS_LABELS: Record<ExecutionStatus, { label: string; tone: string }> = {
  queued: { label: "Queued", tone: "border-sky-600/40 text-sky-700 dark:text-sky-400" },
  preparing: { label: "Preparing (re-verifying)", tone: "border-sky-600/40 text-sky-700 dark:text-sky-400" },
  running: { label: "Running in sandbox", tone: "border-sky-600/40 text-sky-700 dark:text-sky-400" },
  cancelling: { label: "Cancelling", tone: "border-amber-600/40 text-amber-700 dark:text-amber-400" },
  succeeded: { label: "Completed", tone: "border-emerald-600/40 text-emerald-700 dark:text-emerald-400" },
  succeeded_with_warnings: {
    label: "Completed with warnings",
    tone: "border-amber-600/40 text-amber-700 dark:text-amber-400",
  },
  failed: { label: "Failed", tone: "border-destructive/50 text-destructive" },
  cancelled: { label: "Cancelled", tone: "border-muted-foreground/40 text-muted-foreground" },
  timed_out: { label: "Timed out", tone: "border-destructive/50 text-destructive" },
};

const POLL_MS = 2_000;

export type Stage = "structural" | "validated" | "ready" | "approved" | "queued" | "running" | "finished";

/** Why the Run button is disabled (empty: it may run). Pure, for tests. */
export function runBlockers(input: {
  validation: ValidationResponse | null;
  capabilities: Capabilities | null;
  approval: Approval | null;
  active: Execution | null;
}): string[] {
  const out: string[] = [];
  if (input.capabilities && !input.capabilities.sandbox.available) {
    out.push(`Managed execution is unavailable: ${input.capabilities.sandbox.reason ?? "sandbox not ready"}`);
  }
  if (!input.validation) out.push("Run advanced validation first.");
  else if (input.validation.stale) out.push(`The validation report is stale (${input.validation.stale_reasons.join(", ")}). Re-run validation.`);
  else if (input.validation.outcome !== "ready_for_approval") out.push(`Validation outcome is “${input.validation.outcome.replaceAll("_", " ")}”, not ready for approval.`);
  if (!input.approval) out.push("Approve the execution configuration in step 2.");
  else if (input.approval.state !== "valid") {
    out.push(`The approval is ${input.approval.state}${input.approval.invalid_reasons.length ? `: ${input.approval.invalid_reasons.join("; ")}` : ""}.`);
  }
  if (input.active && !input.active.terminal) out.push("A run of this pipeline is already in progress.");
  return out;
}

/** Why approval is unavailable, in the order the user should act (empty: it may be approved).
 * Pure, for tests. The API enforces every gate again; this only explains the next step. */
export function approvalBlockers(input: {
  validation: ValidationResponse | null;
  capabilities: Capabilities | null;
  datasetId: string;
  binding: Binding | null;
}): string[] {
  const out: string[] = [];
  const { validation, capabilities, binding } = input;
  if (capabilities && !capabilities.targets.pandas?.managed_execution) {
    out.push(`Managed execution is unavailable: ${capabilities.sandbox.reason ?? "sandbox not ready"}`);
  }
  if (!validation) out.push("Run advanced validation in “Validation & readiness” above.");
  else if (validation.stale) out.push(`Re-run validation: the report is stale (${validation.stale_reasons.join(", ")}).`);
  else if (validation.outcome !== "ready_for_approval") {
    const f = findingBreakdown(validation.report?.issues);
    const parts = [
      f.blocking ? plural(f.blocking, "blocking issue") : null,
      f.review ? `${plural(f.review, "review finding")} (${f.confirmable} can be confirmed by a reviewer, ${f.needsRevision} need${f.needsRevision === 1 ? "s" : ""} a revision)` : null,
    ].filter(Boolean);
    if (parts.length) out.push(`Validation reports ${parts.join(" and ")}.`);
    if (f.blocking || f.needsRevision) {
      out.push(`Revise the plan to fix ${plural(f.blocking + f.needsRevision, "finding")} that a reviewer cannot confirm, then re-validate.`);
    }
    if (f.confirmable) {
      out.push(`Confirm ${plural(f.confirmable, "eligible finding")} in “Validation & readiness” above (Confirm as reviewer), then re-validate.`);
    }
    if (!parts.length) out.push("Validation needs review before approval.");
  }
  if (!input.datasetId) out.push("Select an input dataset in step 1.");
  else if (!binding) out.push("Checking whether the selected dataset is compatible…");
  else if (!binding.compatible) out.push("Choose a dataset whose columns and types match the plan (see the compatibility findings in step 1).");
  return out;
}

/** The single next action to show at the top of the workspace. Pure, for tests. */
export function nextAction(input: { approveBlockers: string[]; runBlockers: string[]; approved: boolean; selected: Execution | null }): string {
  if (input.selected && !input.selected.terminal) return "The run is in progress; results appear below when it finishes.";
  if (!input.approved) return input.approveBlockers[0] ?? "Review the configuration in step 2, confirm and approve it.";
  if (input.runBlockers.length) return input.runBlockers[0];
  return input.selected ? "Inspect the results below, or run the pipeline again." : "Run the pipeline (step 3).";
}

function seconds(n: number): string {
  if (n < 120) return `${n} s`;
  const m = Math.floor(n / 60);
  return n % 60 ? `${m} min ${n % 60} s` : `${m} min`;
}

const LIMIT_LABELS: { key: string; label: string; format: (n: number) => string }[] = [
  { key: "cpus", label: "CPU", format: (n) => `${n} CPU${n === 1 ? "" : "s"}` },
  { key: "memory_mb", label: "Memory limit", format: (n) => `${n} MB` },
  { key: "timeout_seconds", label: "Maximum duration", format: seconds },
  { key: "pids", label: "Process limit", format: (n) => String(n) },
  { key: "tmpfs_mb", label: "Scratch space", format: (n) => `${n} MB` },
  { key: "max_input_bytes", label: "Maximum input size", format: (n) => bytes(n) },
  { key: "max_input_rows", label: "Maximum input rows", format: (n) => n.toLocaleString() },
  { key: "max_output_bytes", label: "Maximum output size", format: (n) => bytes(n) },
];

/** The effective execution limits as returned by the API, formatted; keys the API did not
 * return are omitted (never filled in with assumed values). Pure, for tests. */
export function limitRows(limits: Record<string, number> | null | undefined): { label: string; value: string }[] {
  if (!limits) return [];
  return LIMIT_LABELS.filter((l) => typeof limits[l.key] === "number").map((l) => ({ label: l.label, value: l.format(limits[l.key]) }));
}

function ConfigRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex gap-2">
      <dt className="text-muted-foreground w-40 shrink-0">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </div>
  );
}

export function currentStage(validation: ValidationResponse | null, approval: Approval | null, run: Execution | null): Stage {
  if (run && !run.terminal) return run.status === "queued" ? "queued" : "running";
  if (run?.terminal) return "finished";
  if (approval?.state === "valid") return "approved";
  if (validation && !validation.stale && validation.outcome === "ready_for_approval") return "ready";
  if (validation && !validation.stale) return "validated";
  return "structural";
}

const STAGES: { key: Stage; label: string }[] = [
  { key: "structural", label: "Structurally valid" },
  { key: "validated", label: "Advanced validation" },
  { key: "ready", label: "Ready for approval" },
  { key: "approved", label: "Approved" },
  { key: "queued", label: "Queued" },
  { key: "running", label: "Running" },
  { key: "finished", label: "Finished" },
];

function short(hash: string | null | undefined): string {
  return hash ? hash.slice(0, 12) : "—";
}

function bytes(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function when(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleString() : "—";
}

function StageTrail({ stage, failed }: { stage: Stage; failed: boolean }) {
  const index = STAGES.findIndex((s) => s.key === stage);
  return (
    <ol className="flex flex-wrap gap-x-3 gap-y-1 text-xs" aria-label="Execution stages">
      {STAGES.map((s, i) => {
        const done = i < index || (i === index && (stage === "finished" || stage === "approved" || stage === "ready"));
        const current = i === index;
        return (
          <li key={s.key} className={cn("flex items-center gap-1", current ? "font-medium" : "text-muted-foreground")} aria-current={current ? "step" : undefined}>
            {current && failed ? (
              <XCircle className="text-destructive size-3.5" aria-hidden />
            ) : done ? (
              <CheckCircle2 className="size-3.5 text-emerald-600" aria-hidden />
            ) : current ? (
              <Loader2 className="size-3.5 animate-spin" aria-hidden />
            ) : (
              <Circle className="size-3.5" aria-hidden />
            )}
            {s.label}
          </li>
        );
      })}
    </ol>
  );
}

export function BindingView({ binding }: { binding: Binding }) {
  // Two separate questions: does the schema match, and may this plan run on this dataset at all?
  const wrongDataset = binding.findings.some((f) => f.code === "dataset_plan_mismatch");
  const others = binding.findings.filter((f) => f.code !== "dataset_plan_mismatch");
  const schemaOk = !others.some((f) => f.severity === "blocking");
  return (
    <div className="space-y-2 text-xs">
      <dl className="grid gap-1 sm:grid-cols-[auto_1fr] sm:gap-x-3">
        <dt className="text-muted-foreground">Schema</dt>
        <dd>
          <span className="font-medium">{schemaOk ? "Compatible" : "Not compatible"}</span> —{" "}
          {binding.matched.length} of {binding.expected.length} declared columns matched
          {schemaOk ? " (names, order and types)" : ""}.
        </dd>
        <dt className="text-muted-foreground">Dataset binding</dt>
        <dd>
          {wrongDataset ? (
            <span className="text-destructive font-medium">Not authorized for this plan</span>
          ) : (
            <span className="font-medium">{binding.compatible ? "Allowed" : "Blocked by the schema check"}</span>
          )}
          {binding.source_kind === "schema_only"
            ? " — schema-only plan bound at run time; the plan itself is unchanged."
            : wrongDataset
              ? " — this plan was built from a different registered dataset, and a plan only runs on the dataset it was planned from."
              : " — the dataset this plan was built from."}
        </dd>
      </dl>
      {wrongDataset ? (
        <div className="rounded-md border border-amber-300 bg-amber-50 p-2 dark:border-amber-800 dark:bg-amber-950/40">
          <p className="font-medium">To run on this dataset</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            <li>select the dataset the plan was built from, or</li>
            <li>create a new plan from this dataset, or</li>
            <li>create a reusable schema-only plan, which can be bound to any dataset with a matching schema.</li>
          </ul>
        </div>
      ) : null}
      {others.length ? (
        <ul className="space-y-1">
          {others.map((f) => (
            <li key={f.code} className={f.severity === "blocking" ? "text-destructive" : "text-amber-700 dark:text-amber-400"}>
              {f.message}
            </li>
          ))}
        </ul>
      ) : null}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[28rem] text-left">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-2 font-normal">Column</th>
              <th className="py-1 pr-2 font-normal">Expected</th>
              <th className="py-1 pr-2 font-normal">Actual</th>
              <th className="py-1 font-normal">Status</th>
            </tr>
          </thead>
          <tbody>
            {binding.expected.map((c) => {
              const t = binding.types.find((x) => x.column === c.name);
              const missing = binding.missing.includes(c.name);
              return (
                <tr key={c.name} className="border-t">
                  <td className="py-1 pr-2 font-mono">{c.name}</td>
                  <td className="py-1 pr-2">{c.type}</td>
                  <td className="py-1 pr-2">{missing ? "missing" : (t?.actual ?? "—")}</td>
                  <td className={cn("py-1", missing || t?.status === "incompatible" ? "text-destructive" : t?.status === "runtime_check" ? "text-amber-700 dark:text-amber-400" : "")}>
                    {missing ? "missing" : (t?.status.replace("_", " ") ?? "—")}
                    {t?.message ? <span className="text-muted-foreground block">{t.message}</span> : null}
                  </td>
                </tr>
              );
            })}
            {binding.additional.map((name) => (
              <tr key={`extra-${name}`} className="border-t">
                <td className="py-1 pr-2 font-mono">{name}</td>
                <td className="py-1 pr-2">—</td>
                <td className="py-1 pr-2">present</td>
                <td className="text-destructive py-1">not declared</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Metric({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-md border p-2">
      <div className="text-muted-foreground text-[11px]">{label}</div>
      <div className="text-sm font-medium tabular-nums">{value}</div>
      {hint ? <div className="text-muted-foreground text-[10px]">{hint}</div> : null}
    </div>
  );
}

function OutputTable({ executionId }: { executionId: string }) {
  const [data, setData] = useState<{ columns: string[]; rows: string[][]; total: number | null } | null>(null);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    const controller = new AbortController();
    getOutputPreview(executionId, offset, 25, controller.signal)
      .then(setData)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      });
    return () => controller.abort();
  }, [executionId, offset]);
  if (error) return <ValidationErrors error={error} fallback="The output preview could not be loaded." />;
  if (!data) return <Loader2 className="size-4 animate-spin" aria-label="Loading output" />;
  return (
    <div className="space-y-2">
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-left text-xs">
          <thead className="bg-muted/50">
            <tr>
              {data.columns.map((c) => (
                <th key={c} className="px-2 py-1 font-mono font-normal whitespace-nowrap">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.rows.map((row, i) => (
              <tr key={offset + i} className="border-t">
                {row.map((cell, j) => (
                  <td key={j} className="px-2 py-1 whitespace-nowrap">
                    {cell === "" ? <span className="text-muted-foreground">null</span> : cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager offset={offset} size={25} total={data.total} count={data.rows.length} onChange={setOffset} />
    </div>
  );
}

function Pager({ offset, size, total, count, onChange }: { offset: number; size: number; total: number | null; count: number; onChange: (n: number) => void }) {
  return (
    <div className="text-muted-foreground flex items-center gap-2 text-xs">
      <span>
        Rows {count ? offset + 1 : 0}–{offset + count}
        {total != null ? ` of ${total}` : ""}
      </span>
      <Button type="button" variant="outline" size="sm" className="h-7" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - size))}>
        Previous
      </Button>
      <Button type="button" variant="outline" size="sm" className="h-7" disabled={count < size || (total != null && offset + count >= total)} onClick={() => onChange(offset + size)}>
        Next
      </Button>
    </div>
  );
}

function RejectedTable({ execution }: { execution: Execution }) {
  const [reason, setReason] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<RejectedPage | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    const controller = new AbortController();
    getRejected(execution.id, { offset, limit: 25, reason }, controller.signal)
      .then(setPage)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      });
    return () => controller.abort();
  }, [execution.id, offset, reason]);
  if (error) return <ValidationErrors error={error} fallback="Rejected records could not be loaded." />;
  if (!page) return <Loader2 className="size-4 animate-spin" aria-label="Loading rejected records" />;
  if (!page.total && !reason) return <p className="text-muted-foreground text-xs">No records were rejected.</p>;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1">
        <Button type="button" size="sm" variant={reason === null ? "secondary" : "outline"} className="h-7 text-xs" onClick={() => { setReason(null); setOffset(0); }}>
          All reasons
        </Button>
        {page.reasons.map((r) => (
          <Button
            key={`${r.step_id}-${r.reason}`}
            type="button"
            size="sm"
            variant={reason === r.reason ? "secondary" : "outline"}
            className="h-7 text-xs"
            onClick={() => {
              setReason(r.reason);
              setOffset(0);
            }}
          >
            {r.reason} ({r.count})
          </Button>
        ))}
      </div>
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-left text-xs">
          <thead className="bg-muted/50">
            <tr>
              <th className="px-2 py-1 font-normal">Source row</th>
              <th className="px-2 py-1 font-normal">Step</th>
              <th className="px-2 py-1 font-normal">Column</th>
              <th className="px-2 py-1 font-normal">Reason</th>
              <th className="px-2 py-1 font-normal">Original record</th>
            </tr>
          </thead>
          <tbody>
            {page.items.map((r) => (
              <tr key={`${r.input_row}-${r.step_id}`} className="border-t align-top">
                <td className="px-2 py-1 tabular-nums">{r.input_row}</td>
                <td className="px-2 py-1 font-mono">{r.step_id}</td>
                <td className="px-2 py-1 font-mono">{r.column ?? "—"}</td>
                <td className="px-2 py-1">{r.reason}</td>
                <td className="px-2 py-1 font-mono text-[11px] break-all">{JSON.stringify(r.record)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager offset={offset} size={25} total={page.total} count={page.items.length} onChange={setOffset} />
    </div>
  );
}

function policyText(policy: Record<string, unknown> | undefined | null): string {
  if (!policy) return "—";
  const mode = String(policy.mode ?? "");
  const bp = typeof policy.threshold_basis_points === "number" ? policy.threshold_basis_points : null;
  return `${mode.replaceAll("_", " ")}${bp != null ? ` (threshold ${percentText(bp)}%)` : ""}`;
}

function Results({ execution, onSaved }: { execution: Execution; onSaved: () => void }) {
  const m = execution.metrics;
  const [tab, setTab] = useState<"output" | "rejected" | "logs">("output");
  const [events, setEvents] = useState<ExecutionEvent[] | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const succeeded = execution.status === "succeeded" || execution.status === "succeeded_with_warnings";

  useEffect(() => {
    if (tab !== "logs") return;
    const controller = new AbortController();
    getExecutionLogs(execution.id, controller.signal)
      .then((p) => setEvents(p.items))
      .catch(() => undefined);
    return () => controller.abort();
  }, [tab, execution.id, execution.status]);

  async function download(what: "output" | "rejected") {
    setError(null);
    try {
      const { blob, filename } = await downloadExecutionFile(execution.id, what);
      saveBlob(blob, filename);
    } catch (err) {
      setError(err);
    }
  }

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await saveAsDataset(execution.id, name.trim() || null);
      onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const rate = m.rejection_basis_points != null ? `${percentText(m.rejection_basis_points)}%` : "—";
  return (
    <section className="space-y-3" aria-label="Execution results">
      {execution.failure_reason ? (
        <p className="border-destructive/40 text-destructive rounded-md border p-2 text-xs">
          <span className="font-medium">{execution.failure_code}</span>: {execution.failure_reason}
        </p>
      ) : null}
      {execution.warnings.length ? (
        <ul className="space-y-1 text-xs text-amber-700 dark:text-amber-400">
          {execution.warnings.map((w) => (
            <li key={w.code}>⚠ {w.message}</li>
          ))}
        </ul>
      ) : null}
      {m.input_rows != null ? (
        <>
          <p className="text-muted-foreground text-[11px]">Measured by this run (not predictions).</p>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Metric label="Input records" value={String(m.input_rows)} />
            <Metric label="Output records" value={String(m.output_rows ?? "—")} />
            <Metric label="Rejected records" value={String(m.rejected_rows ?? 0)} hint={`rejection rate ${rate}`} />
            <Metric label="Filtered / deduplicated" value={`${m.filtered_rows ?? 0} / ${m.deduplicated_rows ?? 0}`} hint="intentional, not rejections" />
            <Metric label="Columns in → out" value={`${m.input_columns ?? "—"} → ${m.output_columns ?? "—"}`} />
            <Metric label="Duration" value={execution.duration_ms != null ? `${(execution.duration_ms / 1000).toFixed(1)} s` : "—"} hint={m.pipeline_ms != null ? `pipeline ${(m.pipeline_ms / 1000).toFixed(2)} s` : undefined} />
            <Metric label="Output size" value={bytes(execution.output_bytes)} />
            <Metric label="Failure policy" value={policyText(m.failure_policy)} />
          </div>
          {m.rows_reconciled === false ? <p className="text-xs text-amber-700">Row counts do not reconcile.</p> : null}
          <div className="text-xs">
            <span className="font-medium">Schema changes (from the approved plan): </span>
            {m.columns_removed?.length ? `removed ${m.columns_removed.join(", ")}; ` : ""}
            {m.columns_renamed && Object.keys(m.columns_renamed).length
              ? `renamed ${Object.entries(m.columns_renamed).map(([a, b]) => `${a} → ${b}`).join(", ")}; `
              : ""}
            {m.columns_retyped && Object.keys(m.columns_retyped).length
              ? `retyped ${Object.entries(m.columns_retyped).map(([a, b]) => `${a} → ${b}`).join(", ")}`
              : ""}
            {!m.columns_removed?.length && !Object.keys(m.columns_renamed ?? {}).length && !Object.keys(m.columns_retyped ?? {}).length ? "none" : ""}
          </div>
        </>
      ) : null}
      {m.failure ? (
        <p className="text-muted-foreground text-xs">
          Diagnostics: {String(m.failure.rows_rejected ?? "?")} of {String(m.failure.rows_read ?? "?")} rows rejected
          {m.failure.limit_rows != null ? `; limit ${String(m.failure.limit_rows)}` : ""}. No output was published.
        </p>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        {execution.has_output ? (
          <Button type="button" size="sm" variant="outline" onClick={() => void download("output")}>
            <Download className="size-4" aria-hidden /> Output CSV
          </Button>
        ) : null}
        {execution.has_rejected ? (
          <Button type="button" size="sm" variant="outline" onClick={() => void download("rejected")}>
            <Download className="size-4" aria-hidden /> Rejected records
          </Button>
        ) : null}
        {succeeded && execution.has_output ? (
          execution.saved_dataset_id ? (
            <Link className="text-xs underline" href={`/datasets?dataset=${execution.saved_dataset_id}`}>
              Saved as dataset — open
            </Link>
          ) : (
            <span className="flex items-center gap-1">
              <Label htmlFor={`save-${execution.id}`} className="sr-only">
                Dataset name
              </Label>
              <Input id={`save-${execution.id}`} value={name} onChange={(e) => setName(e.target.value)} placeholder="Dataset name (optional)" className="h-8 w-48 text-xs" maxLength={120} />
              <Button type="button" size="sm" disabled={busy} onClick={() => void save()}>
                {busy ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Save className="size-4" aria-hidden />} Save as dataset
              </Button>
            </span>
          )
        ) : null}
      </div>
      {error ? <ValidationErrors error={error} fallback="The action failed." /> : null}

      <div role="tablist" aria-label="Result views" className="flex gap-1">
        {(["output", "rejected", "logs"] as const).map((t) => (
          <Button key={t} role="tab" aria-selected={tab === t} type="button" size="sm" variant={tab === t ? "secondary" : "ghost"} className="h-7 text-xs" onClick={() => setTab(t)}>
            {t === "output" ? "Output preview" : t === "rejected" ? "Rejected records" : "Execution log"}
          </Button>
        ))}
      </div>
      {tab === "output" ? (
        execution.has_output ? <OutputTable executionId={execution.id} /> : <p className="text-muted-foreground text-xs">No output was published for this run.</p>
      ) : null}
      {tab === "rejected" ? (
        execution.has_rejected ? <RejectedTable execution={execution} /> : <p className="text-muted-foreground text-xs">No rejected-record file for this run.</p>
      ) : null}
      {tab === "logs" ? (
        <ol className="space-y-1 font-mono text-[11px]">
          {(events ?? []).map((e, i) => (
            <li key={`${e.at}-${i}`}>
              <span className="text-muted-foreground">{new Date(e.at).toLocaleTimeString()}</span> {e.event}
              {e.detail ? <span className="text-muted-foreground"> — {e.detail}</span> : null}
            </li>
          ))}
        </ol>
      ) : null}

      <details className="text-xs">
        <summary className="cursor-pointer">Provenance</summary>
        <dl className="mt-1 grid grid-cols-[10rem_1fr] gap-x-2 gap-y-0.5 font-mono text-[11px]">
          <dt className="text-muted-foreground">Execution</dt>
          <dd>{execution.id}</dd>
          <dt className="text-muted-foreground">Pipeline version</dt>
          <dd>v{execution.version}</dd>
          <dt className="text-muted-foreground">Approval</dt>
          <dd>{execution.approval_id}</dd>
          <dt className="text-muted-foreground">Artifact</dt>
          <dd>{execution.artifact_id ?? "—"}</dd>
          <dt className="text-muted-foreground">Input dataset</dt>
          <dd>{execution.dataset_id ?? "deleted"}</dd>
          <dt className="text-muted-foreground">Sandbox</dt>
          <dd>
            {execution.backend}
            {execution.runner_image ? ` · ${execution.runner_image}` : ""}
            {execution.metrics.runner_image_id ? ` · ${short(execution.metrics.runner_image_id.replace("sha256:", ""))}` : ""}
          </dd>
          <dt className="text-muted-foreground">Output SHA-256</dt>
          <dd>{short(execution.output_sha256)}</dd>
          <dt className="text-muted-foreground">Model calls</dt>
          <dd>{execution.metrics.llm_calls ?? 0}</dd>
        </dl>
      </details>
    </section>
  );
}

/**
 * M6 execution workspace for one valid version: binding, approval, run, results and history.
 * All gates are enforced by the API; the UI only explains why an action is unavailable.
 */
export function ExecutionWorkspace({
  pipelineId,
  version,
  plannedDatasetId,
  failurePolicy,
  refreshKey = 0,
}: {
  pipelineId: string;
  version: number;
  plannedDatasetId: string | null;
  failurePolicy?: FailurePolicySummary | null;
  refreshKey?: number;
}) {
  const [validation, setValidation] = useState<ValidationResponse | null>(null);
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [datasetId, setDatasetId] = useState<string>(plannedDatasetId ?? "");
  const [binding, setBinding] = useState<Binding | null>(null);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [history, setHistory] = useState<Execution[]>([]);
  const [selected, setSelected] = useState<Execution | null>(null);
  const [busy, setBusy] = useState<null | "bind" | "approve" | "run" | "cancel" | "revoke">(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const pollRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const initialDataset = useRef<string | null>(plannedDatasetId);

  const fetchState = useCallback(
    async (signal?: AbortSignal) => {
      const [v, caps, ds, approvals, runs] = await Promise.all([
        getValidation(pipelineId, version, signal),
        getCapabilities(signal),
        listDatasets({ limit: 100 }, signal),
        listApprovals(pipelineId, version, signal),
        listExecutions(pipelineId, signal),
      ]);
      const initial = initialDataset.current;
      const firstBinding = initial ? await checkBinding(pipelineId, version, initial) : null;
      return { v, caps, ds, approvals, runs: runs.items.filter((r) => r.version === version), firstBinding };
    },
    [pipelineId, version],
  );

  const apply = useCallback((state: Awaited<ReturnType<typeof fetchState>>) => {
    setValidation(state.v);
    setCapabilities(state.caps);
    setDatasets(state.ds.items);
    setApproval(state.approvals.find((a) => a.state === "valid") ?? state.approvals[0] ?? null);
    setHistory(state.runs);
    setSelected((prev) => (prev ? (state.runs.find((r) => r.id === prev.id) ?? prev) : (state.runs[0] ?? null)));
    if (state.firstBinding) {
      initialDataset.current = null;
      setBinding(state.firstBinding);
    }
  }, []);

  const reload = useCallback(async () => apply(await fetchState()), [apply, fetchState]);

  useEffect(() => {
    const controller = new AbortController();
    fetchState(controller.signal)
      .then((state) => {
        if (!controller.signal.aborted) apply(state);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [fetchState, apply, refreshKey]);

  // Poll the selected run until it reaches a terminal state (one request at a time).
  useEffect(() => {
    if (!selected || TERMINAL.has(selected.status)) return;
    let stopped = false;
    const controller = new AbortController();
    pollRef.current = setTimeout(() => {
      getExecution(selected.id, controller.signal)
        .then((fresh) => {
          if (stopped) return;
          setSelected(fresh);
          setHistory((h) => h.map((r) => (r.id === fresh.id ? fresh : r)));
        })
        .catch((err: unknown) => {
          if (!controller.signal.aborted) setError(err);
        });
    }, POLL_MS);
    return () => {
      stopped = true;
      controller.abort();
      if (pollRef.current) clearTimeout(pollRef.current);
    };
  }, [selected]);

  const bind = useCallback(
    async (id: string) => {
      setDatasetId(id);
      setBinding(null);
      if (!id) return;
      setBusy("bind");
      try {
        setBinding(await checkBinding(pipelineId, version, id));
      } catch (err) {
        setError(err);
      } finally {
        setBusy(null);
      }
    },
    [pipelineId, version],
  );

  const active = history.find((r) => !r.terminal) ?? null;
  const approvalMatches = approval?.state === "valid" && approval.dataset_id === datasetId;
  const blockers = useMemo(
    () => runBlockers({ validation, capabilities, approval: approvalMatches ? approval : null, active }),
    [validation, capabilities, approval, approvalMatches, active],
  );
  const pandas = capabilities?.targets.pandas;
  const approveBlockers = approvalBlockers({ validation, capabilities, datasetId, binding });
  const shownLimits = approvalMatches && approval ? approval.limits : capabilities?.limits;
  const ttl = capabilities?.limits.approval_ttl_hours;
  const next = nextAction({ approveBlockers, runBlockers: blockers, approved: Boolean(approvalMatches), selected });
  const stage = currentStage(validation, approvalMatches ? approval : null, selected);

  async function doApprove() {
    setBusy("approve");
    setError(null);
    try {
      setApproval(await approve(pipelineId, version, "pandas", datasetId));
      setConfirmed(false);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function doRevoke() {
    if (!approval) return;
    setBusy("revoke");
    setError(null);
    try {
      setApproval(await revokeApproval(approval.id, "Revoked from the Pipeline Builder."));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function doRun() {
    if (!approval) return;
    setBusy("run");
    setError(null);
    try {
      const run = await startExecution(approval.id, crypto.randomUUID());
      setHistory((h) => [run, ...h.filter((r) => r.id !== run.id)]);
      setSelected(run);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function doCancel(run: Execution) {
    setBusy("cancel");
    setError(null);
    try {
      const fresh = await cancelExecution(run.id);
      setSelected(fresh);
      setHistory((h) => h.map((r) => (r.id === fresh.id ? fresh : r)));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  const failed = selected?.status === "failed" || selected?.status === "timed_out";
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Play className="size-4" aria-hidden /> Execution
        </CardTitle>
        <CardDescription>
          Run this exact version on an authorised dataset in the isolated runner. Nothing runs without a current
          “ready for approval” report and your explicit approval; the original dataset is never modified.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? (
          <Loader2 className="size-4 animate-spin" aria-label="Loading execution state" />
        ) : (
          <>
            <StageTrail stage={stage} failed={failed} />
            <p className="text-xs" role="status">
              <span className="font-medium">Next step:</span> {next}
            </p>
            {validation ? (
              <p className="text-muted-foreground text-xs">
                Validation report {short(validation.id)} from {when(validation.created_at)} ·{" "}
                {validation.stale ? <span className="text-destructive">stale</span> : "current"} · validator {validation.validator_version}
              </p>
            ) : null}

            <section className="space-y-2" aria-label="Target and data binding">
              <h3 className="text-sm font-medium">1. Target and input data</h3>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <Badge variant="outline">Python / pandas</Badge>
                {pandas?.managed_execution ? (
                  <span className="flex items-center gap-1 text-emerald-700 dark:text-emerald-400">
                    <ShieldCheck className="size-3.5" aria-hidden /> managed execution available ({capabilities?.sandbox.isolation} sandbox)
                  </span>
                ) : (
                  <span className="text-destructive flex items-center gap-1">
                    <ShieldOff className="size-3.5" aria-hidden /> {capabilities?.sandbox.reason ?? "managed execution unavailable"}
                  </span>
                )}
                <span className="text-muted-foreground">SQL and PySpark: download the package from Generated code and run it in your environment.</span>
              </div>
              <Label htmlFor={`dataset-${pipelineId}-${version}`} className="text-xs">
                Input dataset
              </Label>
              <select
                id={`dataset-${pipelineId}-${version}`}
                className="border-input bg-background h-9 w-full max-w-md rounded-md border px-2 text-sm"
                value={datasetId}
                onChange={(e) => {
                  setConfirmed(false);
                  void bind(e.target.value);
                }}
              >
                <option value="">Select a dataset…</option>
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ({d.row_count ?? "?"} rows){d.id === plannedDatasetId ? " — planned dataset" : ""}
                  </option>
                ))}
              </select>
              {busy === "bind" ? <Loader2 className="size-4 animate-spin" aria-label="Checking compatibility" /> : null}
              {binding ? <BindingView binding={binding} /> : null}
            </section>

            <section className="space-y-2" aria-label="Approval">
              <h3 className="text-sm font-medium">2. Approve this configuration</h3>
              <dl className="space-y-1 rounded-md border p-2 text-xs" aria-label="Execution configuration">
                <ConfigRow label="Pipeline version">v{version}</ConfigRow>
                <ConfigRow label="Runtime target">
                  Python / pandas ({capabilities?.sandbox.isolation ?? "—"} sandbox
                  {capabilities?.sandbox.runner_image ? `, image ${capabilities.sandbox.runner_image}` : ""})
                </ConfigRow>
                <ConfigRow label="Input dataset">
                  {binding ? `${binding.dataset_name}${binding.dataset_rows != null ? ` · ${binding.dataset_rows.toLocaleString()} rows` : ""}` : "not selected"}
                </ConfigRow>
                <ConfigRow label="Validation report">
                  {validation
                    ? `${short(validation.id)} · ${validation.outcome.replaceAll("_", " ")} · ${validation.stale ? "stale" : "current"} · validator ${validation.validator_version}`
                    : "none yet"}
                </ConfigRow>
                <ConfigRow label="Failure policy">
                  {failurePolicy?.label ?? "—"}
                  {failurePolicy?.threshold_basis_points != null ? ` (threshold ${percentText(failurePolicy.threshold_basis_points)}%)` : ""}
                </ConfigRow>
                {limitRows(shownLimits).map((row) => (
                  <ConfigRow key={row.label} label={row.label}>
                    {row.value}
                  </ConfigRow>
                ))}
                <ConfigRow label="Approval validity">
                  {approvalMatches && approval
                    ? `until ${when(approval.expires_at)}, unless revoked or invalidated by a change`
                    : typeof ttl === "number"
                      ? `${ttl} hours from approval, unless revoked or invalidated by a change`
                      : "—"}
                </ConfigRow>
              </dl>
              <p className="text-muted-foreground text-xs">
                {approvalMatches
                  ? "These are the limits recorded in the approval; the runner enforces them."
                  : "These are the effective limits the API reports; approval records them exactly. Approving compiles the pandas package if needed and verifies its integrity first."}
              </p>
              {approvalMatches && approval ? (
                <div className="space-y-1 rounded-md border p-2 text-xs">
                  <p className="flex items-center gap-1 font-medium text-emerald-700 dark:text-emerald-400">
                    <CheckCircle2 className="size-3.5" aria-hidden /> Approved {when(approval.created_at)} · expires {when(approval.expires_at)}
                  </p>
                  <p className="text-muted-foreground font-mono text-[11px]">
                    spec {short(approval.spec_hash)} · package {short(approval.package_sha256)} · report {short(approval.validation_report_id)} · data{" "}
                    {short(approval.dataset_checksum)} · compiler {approval.compiler_version} · validator {approval.validator_version}
                  </p>
                  <Button type="button" size="sm" variant="ghost" className="h-7 text-xs" disabled={busy !== null} onClick={() => void doRevoke()}>
                    Revoke approval
                  </Button>
                </div>
              ) : (
                <>
                  {approval && approval.state !== "valid" ? (
                    <p className="text-xs text-amber-700 dark:text-amber-400">
                      Previous approval is {approval.state}
                      {approval.invalid_reasons.length ? `: ${approval.invalid_reasons.join("; ")}` : ""}.
                    </p>
                  ) : null}
                  <label className="flex items-start gap-2 text-xs">
                    <Checkbox
                      checked={confirmed}
                      onCheckedChange={(v) => setConfirmed(v === true)}
                      disabled={approveBlockers.length > 0}
                      aria-label="Confirm the execution configuration"
                    />
                    <span>
                      I approve running version {version} with the compiled pandas artifact on “{binding?.dataset_name ?? "the selected dataset"}”
                      under the failure policy and resource limits listed above.
                    </span>
                  </label>
                  <Button type="button" size="sm" disabled={!confirmed || busy !== null || approveBlockers.length > 0} onClick={() => void doApprove()}>
                    {busy === "approve" ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <ShieldCheck className="size-4" aria-hidden />} Approve
                  </Button>
                  {approveBlockers.length ? (
                    <ul className="text-muted-foreground list-disc pl-5 text-xs" aria-label="Before you can approve">
                      {approveBlockers.map((b) => (
                        <li key={b}>{b}</li>
                      ))}
                    </ul>
                  ) : !confirmed ? (
                    <p className="text-muted-foreground text-xs">Next: tick the confirmation and approve.</p>
                  ) : null}
                </>
              )}
            </section>

            <section className="space-y-2" aria-label="Run">
              <h3 className="text-sm font-medium">3. Run</h3>
              <div className="flex flex-wrap items-center gap-2">
                <Button type="button" disabled={blockers.length > 0 || busy !== null} onClick={() => void doRun()}>
                  {busy === "run" ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />} Run pipeline
                </Button>
                {selected && !selected.terminal ? (
                  <Button type="button" variant="outline" disabled={busy !== null || selected.status === "cancelling"} onClick={() => void doCancel(selected)}>
                    <Ban className="size-4" aria-hidden /> Cancel
                  </Button>
                ) : null}
                <Button type="button" variant="ghost" size="sm" onClick={() => void reload().catch(setError)}>
                  <RefreshCw className="size-4" aria-hidden /> Refresh
                </Button>
              </div>
              {blockers.length ? (
                <ul className="text-muted-foreground list-disc pl-5 text-xs">
                  {blockers.map((b) => (
                    <li key={b}>{b}</li>
                  ))}
                </ul>
              ) : null}
            </section>

            <SchedulePanel pipelineId={pipelineId} version={version} approval={approvalMatches ? approval : null} />

            {error ? <ValidationErrors error={error} fallback="The execution request failed." /> : null}

            {history.length ? (
              <section className="space-y-2" aria-label="Execution history">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-medium">Runs of this version</h3>
                  <Link className="text-xs underline-offset-4 hover:underline" href={`/operations?tab=executions&pipeline_id=${pipelineId}`}>
                    All runs in the Operations Center
                  </Link>
                </div>
                <ul className="flex flex-wrap gap-1">
                  {history.map((r) => (
                    <li key={r.id}>
                      <button
                        type="button"
                        onClick={() => setSelected(r)}
                        className={cn("rounded-md border px-2 py-1 text-xs", selected?.id === r.id ? "bg-muted" : "")}
                        aria-pressed={selected?.id === r.id}
                      >
                        <Badge variant="outline" className={cn("mr-1 text-[10px]", STATUS_LABELS[r.status].tone)}>
                          {STATUS_LABELS[r.status].label}
                        </Badge>
                        {new Date(r.created_at).toLocaleTimeString()}
                      </button>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}

            {selected ? (
              <section className="space-y-2 border-t pt-3" aria-live="polite">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <Badge variant="outline" className={STATUS_LABELS[selected.status].tone}>
                    {!selected.terminal ? <Loader2 className="mr-1 size-3 animate-spin" aria-hidden /> : null}
                    {STATUS_LABELS[selected.status].label}
                  </Badge>
                  <span className="text-muted-foreground text-xs">
                    queued {when(selected.created_at)} · attempt {selected.attempts}
                    {selected.finished_at ? ` · finished ${when(selected.finished_at)}` : ""}
                    {selected.trigger && selected.trigger !== "manual" ? ` · ${selected.trigger}` : ""}
                  </span>
                  <Link
                    className="ml-auto text-xs underline-offset-4 hover:underline"
                    href={`/operations?tab=executions&execution=${selected.id}&pipeline_id=${pipelineId}`}
                  >
                    {selected.status === "failed" || selected.status === "timed_out" || selected.status === "cancelled"
                      ? "Retry options and timings"
                      : "Timings and lineage"}
                  </Link>
                </div>
                {selected.terminal ? <Results execution={selected} onSaved={() => void reload().catch(setError)} /> : null}
              </section>
            ) : null}
          </>
        )}
      </CardContent>
    </Card>
  );
}
