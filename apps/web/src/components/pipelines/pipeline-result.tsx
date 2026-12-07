"use client";

import Link from "next/link";
import { createPortal } from "react-dom";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  CalendarClock,
  CheckCircle2,
  ChevronDown,
  CircleHelp,
  Code2,
  FileJson,
  GitBranch,
  History,
  Loader2,
  Network,
  Play,
  RefreshCw,
  Scissors,
  ShieldCheck,
  Sparkles,
  XCircle,
  type LucideIcon,
} from "lucide-react";

import { CopyButton } from "@/components/common/feedback";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { ClarificationForm } from "@/components/pipelines/clarification-form";
import { CodeWorkspace } from "@/components/pipelines/code-workspace";
import { ExecutionWorkspace } from "@/components/pipelines/execution-workspace";
import { FailurePolicySection } from "@/components/pipelines/failure-policy";
import { PlanningProgress, usePlanningTimer } from "@/components/pipelines/plan-form";
import { endpointLabel } from "@/components/pipelines/source-inputs";
import { describeStep, OP_LABELS } from "@/components/pipelines/steps";
import { ValidationWorkspace } from "@/components/pipelines/validation-workspace";
import { analyseFlow, qualityLabel, WorkflowCanvas } from "@/components/pipelines/workflow-canvas";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Textarea } from "@/components/ui/textarea";
import {
  revisePipeline,
  type Finding,
  type PipelineSpec,
  type PipelineVersion,
  type PlanResponse,
  type PlanStatus,
} from "@/lib/api/pipelines";
import { formatDate, formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

export { describeStep };

const STATUS: Record<PlanStatus, { label: string; className: string; icon: typeof CheckCircle2 }> = {
  valid: { label: "Structurally valid", className: "bg-success/12 text-[oklch(0.45_0.12_155)] ring-success/25 dark:text-success", icon: CheckCircle2 },
  invalid: { label: "Failed validation", className: "bg-destructive/10 text-destructive ring-destructive/20", icon: XCircle },
  clarification_required: { label: "Needs clarification", className: "bg-warning/15 text-[oklch(0.48_0.12_65)] ring-warning/30 dark:text-warning", icon: CircleHelp },
  unsupported: { label: "Not supported", className: "bg-muted text-muted-foreground ring-border", icon: XCircle },
};

function StatusBadge({ status }: { status: PlanStatus }) {
  const s = STATUS[status];
  const Icon = s.icon;
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium ring-1", s.className)}>
      <Icon className="size-3.5" aria-hidden />
      {s.label}
    </span>
  );
}

function Findings({ findings }: { findings: Finding[] }) {
  if (findings.length === 0) {
    return <p className="text-muted-foreground text-sm">No validation findings.</p>;
  }
  return (
    <ul className="space-y-2">
      {findings.map((f, i) => (
        <li
          key={`${f.code}-${i}`}
          className={cn(
            "flex gap-2.5 rounded-lg border-l-[3px] bg-muted/30 p-3 text-sm",
            f.severity === "error" ? "border-l-destructive" : "border-l-warning",
          )}
        >
          {f.severity === "error" ? (
            <XCircle className="text-destructive mt-0.5 size-4 shrink-0" aria-label="Error" />
          ) : (
            <AlertTriangle className="text-warning mt-0.5 size-4 shrink-0" aria-label="Warning" />
          )}
          <div className="min-w-0">
            <p className="break-words">{f.message}</p>
            <p className="text-muted-foreground mt-0.5 font-mono text-xs">
              {f.code}
              {f.path ? ` · ${f.path}` : ""}
            </p>
          </div>
        </li>
      ))}
    </ul>
  );
}

export type StepPolicyBadge = { sourceId: string; requirements: string[] };

/**
 * Groups policy citations by the step they apply to, one badge per policy source. Several
 * requirements from the same source (P1 cited by three constraints) collapse into one badge whose
 * title lists every requirement, so nothing is lost and React keys (the source id) stay unique.
 * The full per-requirement list is still rendered under "Policy citations".
 */
export function citationsByStep(
  citations: PipelineVersion["policy_citations"],
): Map<string, StepPolicyBadge[]> {
  const byStep = new Map<string, StepPolicyBadge[]>();
  for (const c of citations) {
    for (const stepId of new Set(c.applied_in_steps)) {
      const badges = byStep.get(stepId) ?? [];
      const badge = badges.find((b) => b.sourceId === c.source_id);
      if (badge) {
        if (!badge.requirements.includes(c.requirement)) badge.requirements.push(c.requirement);
      } else {
        badges.push({ sourceId: c.source_id, requirements: [c.requirement] });
      }
      byStep.set(stepId, badges);
    }
  }
  return byStep;
}

function JsonViewer({ value }: { value: unknown }) {
  const text = JSON.stringify(value, null, 2);
  return (
    <div className="relative">
      <CopyButton value={text} className="bg-card absolute top-2 right-2 border" />
      <pre className="bg-muted/40 max-h-[34rem] overflow-auto rounded-xl border p-4 font-mono text-xs leading-relaxed">{text}</pre>
    </div>
  );
}

/** Backend-measured milliseconds: "850 ms" / "0.42 ms" below one second, "2.4 s" above. */
export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return "not measured";
  if (ms < 1) return `${ms.toFixed(2)} ms`;
  if (ms < 1000) return `${ms < 10 ? ms.toFixed(1) : Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`;
}

export function tokenUsage(t: PipelineVersion["planning"]): string {
  const calls = t.inference_calls ?? 0;
  if (calls === 0) return "0 (no model call)";
  if (t.prompt_tokens != null && t.completion_tokens != null) {
    return `${formatNumber(t.prompt_tokens)} in / ${formatNumber(t.completion_tokens)} out`;
  }
  return "not reported by the model";
}

function Trace({ version }: { version: PipelineVersion }) {
  const t = version.planning;
  const timings = t.timings;
  const calls = t.inference_calls ?? 0;
  const cell = "bg-muted/30 rounded-lg border px-3.5 py-3";
  return (
    <dl className="grid grid-cols-2 gap-2.5 text-sm lg:grid-cols-4">
      <div className={cell}>
        <dt className="text-muted-foreground text-xs">Model calls</dt>
        <dd className="mt-0.5 text-base font-semibold tabular-nums">
          {calls}
          {calls === 0 && t.deterministic ? " (deterministic)" : ""}
        </dd>
      </div>
      <div className={cell}>
        <dt className="text-muted-foreground text-xs">Inference tokens</dt>
        <dd className="mt-0.5 font-semibold">{tokenUsage(t)}</dd>
      </div>
      <div className={cell}>
        <dt className="text-muted-foreground text-xs">Total time</dt>
        <dd className="mt-0.5 text-base font-semibold tabular-nums">{formatDuration(timings?.total_ms ?? t.duration_ms)}</dd>
      </div>
      <div className={cell}>
        <dt className="text-muted-foreground text-xs">Policy sources</dt>
        <dd className="mt-0.5 text-base font-semibold tabular-nums">{t.policy_sources ?? 0}</dd>
      </div>
      <div className="col-span-2 lg:col-span-4">
        <dt className="text-muted-foreground text-xs">Breakdown</dt>
        <dd className="text-xs tabular-nums">
          Analysis {timings ? (timings.analysis_ms == null ? "not run" : formatDuration(timings.analysis_ms)) : "not measured"}
          {" · "}Inference {calls === 0 ? "0 ms (none)" : formatDuration(t.inference_ms ?? null)}
          {" · "}Planner {formatDuration(t.duration_ms)}
        </dd>
      </div>
      {t.coverage ? (
        <div className="col-span-2 lg:col-span-4">
          <dt className="text-muted-foreground text-xs">Your decisions</dt>
          <dd className="text-xs">
            {t.coverage.accepted} applied, {t.coverage.retained} column(s) kept, {t.coverage.rejected} operation(s)
            rejected —{" "}
            {t.coverage.represented ? "all verified in the plan" : `not represented: ${t.coverage.violations.join(", ")}`}
            {t.coverage.corrected.length ? ` (corrected deterministically: ${t.coverage.corrected.join(", ")})` : ""}.
          </dd>
        </div>
      ) : null}
      {t.llm_context && (t.inference_calls ?? 0) === 0 ? (
        <div className="col-span-2 lg:col-span-4">
          <dt className="text-muted-foreground text-xs">Sent to the model</dt>
          <dd className="text-xs">Nothing: no model call was made for this version.</dd>
        </div>
      ) : t.llm_context ? (
        <div className="col-span-2 rounded-lg border border-dashed px-3.5 py-3 lg:col-span-4">
          <dt className="text-muted-foreground flex items-center gap-1.5 text-xs">
            <ShieldCheck className="text-primary size-3.5" aria-hidden /> Sent to the model
          </dt>
          <dd className="mt-1 text-xs leading-relaxed">
            {t.llm_context.model ?? t.model} at {endpointLabel(t.llm_context.endpoint)}
            {t.llm_context.correction_calls ? ` (${t.llm_context.correction_calls} correction call(s) also carried validator feedback)` : ""}:{" "}
            {t.llm_context.columns_sent} column(s) with {t.llm_context.column_fields.join(", ")}
            {t.llm_context.row_count_sent ? ", row count" : ""}; {t.llm_context.policy_notes} policy note(s);{" "}
            {t.policy_sources_sent?.filter((s) => s.origin === "document").length ?? 0} document excerpt(s).
            Never sent: {t.llm_context.never_sent.join(", ")}.
          </dd>
        </div>
      ) : null}
    </dl>
  );
}

// --------------------------------------------------------------------------------- panels

function Section({
  title,
  description,
  icon: Icon,
  children,
  action,
}: {
  title: string;
  description?: React.ReactNode;
  icon?: LucideIcon;
  children: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <section className="bg-card ring-foreground/[0.07] shadow-card rounded-xl ring-1">
      <header className="flex flex-wrap items-start justify-between gap-3 px-5 pt-4 pb-3">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 text-[15px] font-semibold tracking-tight">
            {Icon ? <Icon className="text-muted-foreground size-4" aria-hidden /> : null}
            {title}
          </h3>
          {description ? <div className="text-muted-foreground mt-1 text-[13px] leading-relaxed">{description}</div> : null}
        </div>
        {action}
      </header>
      <div className="px-5 pb-5">{children}</div>
    </section>
  );
}

// -------------------------------------------------------------------------------- inspector

function WorkflowInspector({
  spec,
  version,
  selected,
  onClose,
}: {
  spec: PipelineSpec;
  version: PipelineVersion;
  selected: string | null;
  onClose: () => void;
}) {
  const flow = useMemo(() => analyseFlow(spec), [spec]);
  const impact = flow.find((f) => f.step.id === selected);
  const outputCols = flow.length ? flow[flow.length - 1].after : spec.schema.columns.map((c) => c.name);
  const citations = version.policy_citations.filter((c) => selected && c.applied_in_steps.includes(selected));

  const body = (() => {
    if (selected === "__source") {
      return (
        <>
          <InspectorTitle eyebrow="Input" title={spec.source.type === "csv" ? "Registered dataset" : "Schema-only source"} />
          <KV k="Columns" v={String(spec.schema.columns.length)} />
          <ColumnTable columns={spec.schema.columns} />
        </>
      );
    }
    if (selected === "__output") {
      return (
        <>
          <InspectorTitle eyebrow="Output" title={spec.output.type === "managed_dataset" ? "Workspace dataset" : "PostgreSQL table"} />
          {spec.output.type === "managed_dataset" ? <KV k="Dataset name" v={spec.output.dataset_name} mono /> : <KV k="Table" v={`${spec.output.schema}.${spec.output.table}`} mono />}
          <KV k="Failure policy" v={qualityLabel(spec)} />
          <KV k="Columns written" v={String(outputCols.length)} />
          <ChipList items={outputCols} />
        </>
      );
    }
    if (impact) {
      const { step } = impact;
      return (
        <>
          <InspectorTitle eyebrow={`Step ${impact.index + 1} · ${step.id}`} title={OP_LABELS[step.op] ?? step.op} />
          {step.description ? <p className="text-muted-foreground text-[13px] leading-relaxed">{step.description}</p> : null}
          <div>
            <p className="eyebrow mb-1.5">Parameters</p>
            <dl className="divide-y rounded-lg border text-[13px]">
              {Object.entries(step.params).map(([k, v]) => (
                <div key={k} className="grid grid-cols-[7rem_minmax(0,1fr)] gap-2 px-3 py-2">
                  <dt className="text-muted-foreground font-mono text-xs">{k}</dt>
                  <dd className="font-mono text-xs break-words">{typeof v === "string" ? v : JSON.stringify(v)}</dd>
                </div>
              ))}
            </dl>
          </div>
          <div>
            <p className="eyebrow mb-1.5">Schema impact</p>
            <p className="text-[13px] tabular-nums">
              {impact.before.length} → {impact.after.length} columns
            </p>
            {impact.dropped.length ? (
              <div className="mt-2">
                <p className="text-muted-foreground mb-1 flex items-center gap-1 text-xs">
                  <Scissors className="size-3" aria-hidden /> Removed
                </p>
                <ChipList items={impact.dropped} tone="warning" />
              </div>
            ) : null}
            {impact.renamed.length ? (
              <ul className="mt-2 space-y-1 font-mono text-xs">
                {impact.renamed.map(([a, b]) => (
                  <li key={a}>
                    {a} <ArrowRight className="text-muted-foreground inline size-3" aria-hidden /> {b}
                  </li>
                ))}
              </ul>
            ) : null}
            {impact.typeChanges.length ? (
              <ul className="mt-2 space-y-1 text-xs">
                {impact.typeChanges.map(([c, from, to]) => (
                  <li key={c}>
                    <span className="font-mono">{c}</span>: <span className="text-muted-foreground">{from}</span> → <span className="font-medium">{to}</span>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
          {impact.outcome || impact.loss.length ? (
            <div>
              <p className="eyebrow mb-1.5">Row and value outcomes</p>
              <ul className="space-y-1.5 text-[13px]">
                {impact.outcome ? <li>{impact.outcome}.</li> : null}
                {impact.loss.map((l) => (
                  <li key={l.text} className="flex items-start gap-1.5">
                    <AlertTriangle className={cn("mt-0.5 size-3.5 shrink-0", l.level === "stop" ? "text-destructive" : "text-warning")} aria-hidden />
                    {l.text}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          <div>
            <p className="eyebrow mb-1.5">Policy citations</p>
            {citations.length === 0 ? (
              <p className="text-muted-foreground text-[13px]">No policy requirement cites this step.</p>
            ) : (
              <ul className="space-y-2">
                {citations.map((c, i) => (
                  <li key={`${c.source_id}-${i}`} className="rounded-lg border p-2.5 text-[13px]">
                    <span className="text-primary font-mono text-xs font-semibold">{c.source_id}</span> · {c.document_name}
                    <p className="mt-1">{c.requirement}</p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      );
    }
    return null;
  })();

  if (!body) return null;
  return (
    <div aria-label="Inspector" className="space-y-4">
      <button type="button" onClick={onClose} className="text-muted-foreground hover:text-foreground float-right text-xs font-medium">
        Close
      </button>
      {body}
    </div>
  );
}

/** Plan-level summary: size, information loss and the route to validation. Shown beside the saved pipelines. */
export function PlanSummary({ spec, onValidate }: { spec: PipelineSpec; onValidate: () => void }) {
  const flow = useMemo(() => analyseFlow(spec), [spec]);
  const outputCols = flow.length ? flow[flow.length - 1].after : spec.schema.columns.map((c) => c.name);
  const dropped = flow.flatMap((f) => f.dropped);
  const rowSteps = flow.filter((f) => f.loss.some((l) => l.level === "rows" || l.level === "stop"));
  return (
    <section aria-label="Plan summary" className="bg-card ring-foreground/[0.07] shadow-card animate-fade-up space-y-4 rounded-xl p-4 ring-1">
        <InspectorTitle eyebrow="Workflow" title="Plan summary" />
      <div className="grid grid-cols-3 gap-2 text-center">
        <Stat k="Steps" v={spec.steps.length} />
        <Stat k="Cols in" v={spec.schema.columns.length} />
        <Stat k="Cols out" v={outputCols.length} />
      </div>
      <div>
        <p className="eyebrow mb-1.5">Information loss</p>
        {dropped.length === 0 && rowSteps.length === 0 ? (
          <p className="text-muted-foreground text-[13px]">No step removes columns or rows.</p>
        ) : (
          <ul className="space-y-1.5 text-[13px]">
            {dropped.length ? (
              <li className="flex items-start gap-1.5">
                <Scissors className="text-warning mt-0.5 size-3.5 shrink-0" aria-hidden />
                {dropped.length} column(s) removed: <span className="font-mono text-xs">{dropped.join(", ")}</span>
              </li>
            ) : null}
            {rowSteps.length ? (
              <li className="flex items-start gap-1.5">
                <AlertTriangle className="text-warning mt-0.5 size-3.5 shrink-0" aria-hidden />
                <span>
                  {rowSteps.length} step(s) can remove or reject rows: <span className="font-mono text-xs">{rowSteps.map((r) => r.step.id).join(", ")}</span>
                </span>
              </li>
            ) : null}
          </ul>
        )}
      </div>
      <div className="bg-primary/[0.04] border-primary/15 rounded-lg border p-3 text-[13px] leading-relaxed">
        <p className="font-medium">Structure is checked; compliance is not yet.</p>
        <p className="text-muted-foreground mt-1">
          Requirement coverage, policy compliance and synthetic tests are decided in the Validation stage.
        </p>
        <Button size="sm" variant="outline" className="mt-2.5" onClick={onValidate}>
          <ShieldCheck className="size-3.5" aria-hidden /> Open validation
        </Button>
      </div>
      <p className="text-muted-foreground text-xs">Select a node to inspect its parameters, schema impact and citations.</p>
    </section>
  );
}

function InspectorTitle({ eyebrow, title }: { eyebrow: string; title: string }) {
  return (
    <div>
      <p className="eyebrow truncate">{eyebrow}</p>
      <p className="mt-0.5 text-base font-semibold tracking-tight">{title}</p>
    </div>
  );
}
function KV({ k, v, mono }: { k: string; v: string; mono?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-[13px]">
      <span className="text-muted-foreground">{k}</span>
      <span className={cn("truncate text-right font-medium", mono && "font-mono text-xs")}>{v}</span>
    </div>
  );
}
function Stat({ k, v }: { k: string; v: number }) {
  return (
    <div className="bg-muted/40 rounded-lg border px-2 py-2">
      <p className="text-lg font-semibold tabular-nums">{v}</p>
      <p className="text-muted-foreground text-[11px]">{k}</p>
    </div>
  );
}
function ChipList({ items, tone }: { items: string[]; tone?: "warning" }) {
  return (
    <ul className="flex flex-wrap gap-1">
      {items.map((c) => (
        <li key={c} className={cn("rounded-md px-1.5 py-0.5 font-mono text-[11px] ring-1", tone === "warning" ? "bg-warning/12 ring-warning/30" : "bg-muted ring-border")}>
          {c}
        </li>
      ))}
    </ul>
  );
}
function ColumnTable({ columns }: { columns: { name: string; type: string; nullable: boolean }[] }) {
  return (
    <div className="max-h-72 overflow-auto rounded-lg border">
      <table className="w-full text-xs">
        <thead className="bg-muted/70 text-muted-foreground sticky top-0 text-left">
          <tr>
            <th className="px-2.5 py-1.5 font-medium">Column</th>
            <th className="px-2.5 py-1.5 font-medium">Type</th>
            <th className="px-2.5 py-1.5 font-medium">Null</th>
          </tr>
        </thead>
        <tbody>
          {columns.map((c) => (
            <tr key={c.name} className="border-t">
              <td className="px-2.5 py-1.5 font-mono">{c.name}</td>
              <td className="px-2.5 py-1.5">{c.type}</td>
              <td className="px-2.5 py-1.5">{c.nullable ? "yes" : "no"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------------- stages

type Stage = "plan" | "workflow" | "validation" | "code" | "execution" | "history";

const STAGES: { key: Stage; label: string; icon: LucideIcon; needsSpec: boolean }[] = [
  { key: "plan", label: "Planning", icon: Sparkles, needsSpec: false },
  { key: "workflow", label: "Workflow", icon: Network, needsSpec: false },
  { key: "validation", label: "Validation", icon: ShieldCheck, needsSpec: true },
  { key: "code", label: "Code", icon: Code2, needsSpec: true },
  { key: "execution", label: "Approve & run", icon: Play, needsSpec: true },
  { key: "history", label: "Versions & schedules", icon: History, needsSpec: false },
];

function StageNav({ stage, onChange, available }: { stage: Stage; onChange: (s: Stage) => void; available: (s: Stage) => boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [bar, setBar] = useState<{ left: number; width: number } | null>(null);
  useLayoutEffect(() => {
    const el = ref.current?.querySelector<HTMLElement>(`[data-stage="${stage}"]`);
    if (el) setBar({ left: el.offsetLeft, width: el.offsetWidth });
  }, [stage]);
  return (
    <div ref={ref} role="tablist" aria-label="Pipeline stages" className="relative -mb-px flex gap-1 overflow-x-auto">
      {STAGES.map((s, i) => {
        const enabled = available(s.key);
        const active = stage === s.key;
        return (
          <button
            key={s.key}
            type="button"
            role="tab"
            data-stage={s.key}
            aria-selected={active}
            aria-controls={`stage-${s.key}`}
            disabled={!enabled}
            title={enabled ? undefined : "Available once the plan is structurally valid"}
            onClick={() => onChange(s.key)}
            className={cn(
              "group/stage relative flex shrink-0 items-center gap-2 px-3 py-3 text-[13px] font-medium whitespace-nowrap transition-colors outline-none",
              "focus-visible:ring-ring/50 rounded-t-md focus-visible:ring-2",
              active ? "text-foreground" : "text-muted-foreground hover:text-foreground",
              !enabled && "cursor-not-allowed opacity-45 hover:text-muted-foreground",
            )}
          >
            <span
              className={cn(
                "flex size-5 items-center justify-center rounded-full text-[10px] font-semibold tabular-nums transition-colors",
                active ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground",
              )}
            >
              {i + 1}
            </span>
            <s.icon className="size-3.5 sm:hidden" aria-hidden />
            <span className="hidden sm:inline">{s.label}</span>
          </button>
        );
      })}
      {bar ? (
        <span
          aria-hidden
          className="bg-primary absolute bottom-0 h-0.5 rounded-full transition-[left,width] duration-300 ease-[var(--ease-out-quint)]"
          style={{ left: bar.left, width: bar.width }}
        />
      ) : null}
    </div>
  );
}

// ------------------------------------------------------------------------------- workspace

export function PipelineResult({
  version,
  versions,
  latestVersion,
  onSelectVersion,
  onRevised,
  summarySlot = null,
}: {
  version: PipelineVersion;
  versions: PipelineVersion[];
  latestVersion: number;
  onSelectVersion: (version: number) => void;
  onRevised: (result: PlanResponse) => void;
  /** Where the plan summary is shown (beside the saved pipelines on desktop); inline below the workflow otherwise. */
  summarySlot?: HTMLElement | null;
}) {
  const spec = version.status === "valid" ? (version.spec as unknown as PipelineSpec | null) : null;
  const [stage, setStage] = useState<Stage>(spec ? "workflow" : "plan");
  const [specView, setSpecView] = useState<"canvas" | "json">("canvas");
  const [node, setNode] = useState<string | null>(null);
  const [instruction, setInstruction] = useState("");
  const [revising, setRevising] = useState(false);
  const [validationKey, setValidationKey] = useState(0);
  const [reviseError, setReviseError] = useState<unknown>(null);
  const [expanded, setExpanded] = useState(false);
  const seconds = usePlanningTimer(revising);
  const citedSteps = citationsByStep(version.policy_citations);
  const errors = version.findings.filter((f) => f.severity === "error");
  const available = (s: Stage) => !STAGES.find((x) => x.key === s)?.needsSpec || Boolean(spec);
  const flow = useMemo(() => (spec ? analyseFlow(spec) : []), [spec]);
  const outCols = spec ? (flow.length ? flow[flow.length - 1].after.length : spec.schema.columns.length) : null;
  const summary = spec ? <PlanSummary spec={spec} onValidate={() => setStage("validation")} /> : null;

  async function revise(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRevising(true);
    setReviseError(null);
    try {
      const result = await revisePipeline(version.pipeline_id, {
        base_version: latestVersion,
        instruction: instruction.trim(),
        use_policies: version.document_ids.length > 0 || version.policy_citations.length > 0,
      });
      setInstruction("");
      onRevised(result);
    } catch (err) {
      setReviseError(err);
    } finally {
      setRevising(false);
    }
  }

  const description = spec?.metadata.description || version.requirement;

  return (
    <div className="space-y-5">
      {summary && summarySlot ? createPortal(summary, summarySlot) : null}
      {/* Identity header */}
      <header className="bg-card ring-foreground/[0.07] shadow-card animate-fade-up overflow-hidden rounded-xl ring-1">
        <div className="relative px-5 pt-5 pb-0">
          <div className="brand-gradient pointer-events-none absolute -top-20 right-10 size-48 rounded-full opacity-[0.08] blur-3xl" aria-hidden />
          <div className="flex flex-wrap items-start gap-x-6 gap-y-3">
            <div className="min-w-[min(100%,22rem)] flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="font-mono text-lg font-semibold tracking-tight break-all">{spec?.metadata.name ?? `Version ${version.version}`}</h2>
                <StatusBadge status={version.status} />
                {version.requires_review ? (
                  <span className="bg-warning/15 ring-warning/30 inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium text-[oklch(0.48_0.12_65)] ring-1 dark:text-warning">
                    <CircleHelp className="size-3.5" aria-hidden />
                    Review required
                  </span>
                ) : null}
                <DropdownMenu>
                  <DropdownMenuTrigger className="hover:bg-muted focus-visible:ring-ring/50 inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-medium outline-none focus-visible:ring-2">
                    <Badge variant="outline" className="border-0 p-0 text-xs">v{version.version}</Badge>
                    {versions.length > 1 ? <ChevronDown className="size-3" aria-hidden /> : null}
                    <span className="sr-only">Switch version</span>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="start" className="w-72">
                    <DropdownMenuLabel className="text-muted-foreground text-xs">Versions (immutable)</DropdownMenuLabel>
                    <DropdownMenuRadioGroup value={String(version.version)} onValueChange={(v) => onSelectVersion(Number(v))}>
                      {versions.map((v) => (
                        <DropdownMenuRadioItem key={v.id} value={String(v.version)}>
                          <span className="font-medium">v{v.version}</span>
                          <span className="text-muted-foreground ml-auto truncate text-[11px]">{formatDate(v.created_at)}</span>
                        </DropdownMenuRadioItem>
                      ))}
                    </DropdownMenuRadioGroup>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
              <p className={cn("text-foreground/85 mt-2 max-w-4xl text-[14.5px] leading-relaxed", !expanded && "line-clamp-2")}>{description}</p>
              {description.length > 180 ? (
                <button type="button" className="text-primary mt-0.5 text-xs font-medium" onClick={() => setExpanded((e) => !e)}>
                  {expanded ? "Show less" : "Show full requirement"}
                </button>
              ) : null}
              <p className="text-muted-foreground mt-2 flex flex-wrap items-center gap-x-1 text-xs">
                {version.source_kind === "schema" ? "Schema-only source" : "Dataset"} <strong className="text-foreground/80 font-mono">{version.dataset_snapshot.name}</strong> · {formatDate(version.created_at)}
                {version.spec_hash ? (
                  <>
                    {" · "}
                    <span className="inline-flex items-center gap-0.5 whitespace-nowrap">
                      hash <code>{version.spec_hash.slice(0, 12)}</code>
                      <CopyButton value={version.spec_hash} label="Copy specification hash" iconOnly className="py-0.5" />
                    </span>
                  </>
                ) : null}
              </p>
              {version.revision_instruction ? <p className="text-muted-foreground mt-1 text-xs">Revision: “{version.revision_instruction}”</p> : null}
              {version.status === "valid" ? (
                <p className="text-muted-foreground mt-1 text-xs">
                  Checked: allowlisted operations, columns at every step, types, destination and that citations point at the sources provided. Requirement and policy compliance is checked by Validation &amp; readiness below.
                </p>
              ) : null}
              {version.requires_review ? (
                <p role="note" className="mt-2 rounded-lg bg-warning/10 px-3 py-2 text-xs font-medium text-[oklch(0.45_0.12_65)] dark:text-warning">
                  This revision removes or weakens a step that implemented a cited policy requirement in version {String(version.planning.mandatory_baseline_version ?? "")}. It must be reviewed before approval; see the policy_constraint_weakened findings.
                </p>
              ) : null}
            </div>
            {spec ? (
              <dl className="grid shrink-0 grid-cols-3 gap-2 text-center">
                <div className="bg-muted/40 rounded-lg border px-3 py-2">
                  <dt className="text-muted-foreground text-[11px]">Steps</dt>
                  <dd className="text-lg font-semibold tabular-nums">{spec.steps.length}</dd>
                </div>
                <div className="bg-muted/40 rounded-lg border px-3 py-2">
                  <dt className="text-muted-foreground text-[11px]">Columns</dt>
                  <dd className="text-lg font-semibold tabular-nums">
                    {spec.schema.columns.length}
                    <span className="text-muted-foreground mx-0.5 text-sm">→</span>
                    {outCols}
                  </dd>
                </div>
                <div className="bg-muted/40 rounded-lg border px-3 py-2">
                  <dt className="text-muted-foreground text-[11px]">Citations</dt>
                  <dd className="text-lg font-semibold tabular-nums">{version.policy_citations.length}</dd>
                </div>
              </dl>
            ) : null}
          </div>
          <div className="mt-4 border-b">
            <StageNav stage={stage} onChange={setStage} available={available} />
          </div>
        </div>
      </header>

      {/* Planning */}
      <div id="stage-plan" role="tabpanel" hidden={stage !== "plan"} className="space-y-5">
        {version.status === "clarification_required" ? (
          <Section title="Clarification" icon={CircleHelp} description="Answer these to continue planning. Nothing is applied until you answer.">
            <ClarificationForm
              key={`${version.pipeline_id}-${version.version}`}
              pipelineId={version.pipeline_id}
              baseVersion={version.version}
              questions={version.clarification_questions}
              usePolicies={version.document_ids.length > 0 || version.policy_notes.length > 0}
              editable={version.version === latestVersion}
              onAnswered={onRevised}
              intelligence={version.planning.intelligence}
            />
          </Section>
        ) : null}

        {version.status === "unsupported" ? (
          <div className="bg-muted/40 rounded-xl border p-4 text-sm">
            <p className="font-medium">This requirement needs operations the planner does not support.</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {(version.planning.unsupported_reasons ?? []).map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
            <p className="text-muted-foreground mt-2 text-xs">
              Supported: column selection and renaming, deduplication, missing values, type casts, trimming, row filters and validations. Revise the requirement below.
            </p>
          </div>
        ) : null}

        {version.status === "invalid" ? (
          <div className="border-destructive/25 bg-destructive/5 rounded-xl border p-4 text-sm">
            <p className="font-medium">
              The model&apos;s plan failed validation after {version.planning.inference_calls ?? 0} attempt(s) and was not saved as a valid plan.
            </p>
            <p className="text-muted-foreground text-xs">
              {version.planning.stop_reason === "repeated_identical_output" ? "Planning stopped early because the model repeated the same invalid plan. " : ""}
              Review the findings, then revise the requirement or add details below.
            </p>
          </div>
        ) : null}

        <div className="grid gap-5 2xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
          <div className="space-y-5">
            <Section title="Planning trace" icon={Sparkles} description={version.planning.deterministic ? "Built directly from your answers: no model call was needed." : "What planning cost and what the model received."}>
              <Trace version={version} />
            </Section>

            {spec && (spec.assumptions.length > 0 || spec.warnings.length > 0) ? (
              <Section title="Assumptions and warnings" icon={AlertTriangle} description="Assumptions are the planner's, not policy. Review them before approval.">
                <div className="grid gap-4 sm:grid-cols-2">
                  {spec.assumptions.length > 0 ? (
                    <div>
                      <p className="eyebrow mb-1.5">Assumptions (not policy)</p>
                      <ul className="list-disc space-y-1 pl-5 text-sm">
                        {spec.assumptions.map((a) => (
                          <li key={a}>{a}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  {spec.warnings.length > 0 ? (
                    <div>
                      <p className="eyebrow mb-1.5">Warnings</p>
                      <ul className="list-disc space-y-1 pl-5 text-sm">
                        {spec.warnings.map((w) => (
                          <li key={w}>{w}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              </Section>
            ) : null}

            {version.status === "valid" && version.failure_policy ? (
              <Section
                title="Data quality & failure policy"
                icon={ShieldCheck}
                description="Row-level outcomes come from each step's on_failure / on_error; this policy decides whether the run succeeds, warns or fails. Operation-level fail_pipeline always stops the run."
              >
                <FailurePolicySection key={`policy-${version.pipeline_id}-${version.version}`} version={version} onRevised={onRevised} />
              </Section>
            ) : null}
          </div>

          <div className="space-y-5">
            <Section
              title="Structural checks (planning)"
              icon={CheckCircle2}
              description={
                <>
                  {version.status === "clarification_required" || version.status === "unsupported"
                    ? "No plan to validate yet."
                    : errors.length > 0
                      ? `${errors.length} blocking error(s).`
                      : version.requires_review
                        ? "No blocking errors; human review required (see warnings)."
                        : "Schema, operation and allowlist checks passed."}{" "}
                  {version.status === "valid" ? "This proves structure only — requirement coverage, policy compliance and readiness are decided by Validation & readiness." : ""}
                </>
              }
            >
              <Findings findings={version.findings} />
            </Section>

            <Section title="Policy citations" icon={BookOpen} description="Requirements stated in your indexed documents or policy notes.">
              {version.policy_citations.length === 0 ? (
                <p className="text-muted-foreground text-sm">No policy requirements were cited.</p>
              ) : (
                <ul className="space-y-3">
                  {version.policy_citations.map((c, i) => (
                    <li key={`${c.source_id}-${i}`} className="rounded-lg border p-3 text-sm">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="outline">{c.source_id}</Badge>
                        <span className="font-medium">{c.document_name}</span>
                        <Badge variant="secondary" className="text-xs">
                          {c.origin === "provided" ? "Policy note" : "Document"}
                        </Badge>
                        {c.section ? <span className="text-muted-foreground text-xs">{c.section}</span> : null}
                      </div>
                      <p className="mt-1.5">{c.requirement}</p>
                      <blockquote className="text-muted-foreground border-primary/30 mt-1.5 border-l-2 pl-2.5 text-xs whitespace-pre-line">
                        {c.excerpt.length > 400 ? `${c.excerpt.slice(0, 400)}…` : c.excerpt}
                      </blockquote>
                      {c.applied_in_steps.length ? <p className="text-muted-foreground mt-1.5 text-xs">Applied in: {c.applied_in_steps.join(", ")}</p> : null}
                    </li>
                  ))}
                </ul>
              )}
            </Section>

            <Section title="Revise" icon={RefreshCw} description={`Creates version ${latestVersion + 1} from version ${latestVersion}. Earlier versions stay unchanged.`}>
              <form className="space-y-3" onSubmit={revise}>
                <Textarea
                  rows={3}
                  maxLength={4000}
                  value={instruction}
                  onChange={(e) => setInstruction(e.target.value)}
                  placeholder={version.status === "clarification_required" ? "Answer the questions above to continue." : "e.g. Also trim whitespace in the country column."}
                  aria-label="Revision instruction"
                  id="revise-instruction"
                  disabled={version.status === "clarification_required"}
                  required
                />
                {revising ? <PlanningProgress seconds={seconds} /> : null}
                {reviseError ? <ErrorNotice error={reviseError} fallback="Revision failed." /> : null}
                <div className="flex justify-end">
                  <Button type="submit" disabled={revising || !instruction.trim()}>
                    {revising ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <RefreshCw className="size-4" aria-hidden />}
                    Regenerate
                  </Button>
                </div>
              </form>
            </Section>
          </div>
        </div>
      </div>

      {/* Workflow */}
      <div id="stage-workflow" role="tabpanel" hidden={stage !== "workflow"}>
        {version.spec ? (
          <div className="space-y-5">
            <section className="min-w-0 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-[15px] font-semibold tracking-tight">{spec ? "Transformation workflow" : "Rejected draft"}</h3>
                <div className="bg-muted inline-flex gap-0.5 rounded-lg p-0.5" role="tablist" aria-label="Plan view">
                  {spec ? (
                    <button
                      type="button"
                      role="tab"
                      aria-selected={specView === "canvas"}
                      onClick={() => setSpecView("canvas")}
                      className={cn("flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors", specView === "canvas" ? "bg-background shadow-card text-foreground" : "text-muted-foreground hover:text-foreground")}
                    >
                      <GitBranch className="size-3.5" aria-hidden /> Workflow
                    </button>
                  ) : null}
                  <button
                    type="button"
                    role="tab"
                    aria-selected={specView === "json" || !spec}
                    onClick={() => setSpecView("json")}
                    className={cn("flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors", specView === "json" || !spec ? "bg-background shadow-card text-foreground" : "text-muted-foreground hover:text-foreground")}
                  >
                    <FileJson className="size-3.5" aria-hidden /> JSON
                  </button>
                </div>
              </div>
              {spec && specView === "canvas" ? (
                <WorkflowCanvas
                  spec={spec}
                  citedSteps={citedSteps}
                  selected={node}
                  onSelect={setNode}
                  inspector={node ? <WorkflowInspector spec={spec} version={version} selected={node} onClose={() => setNode(null)} /> : null}
                />
              ) : (
                <JsonViewer value={version.spec} />
              )}
            </section>
            {summary && !summarySlot && specView === "canvas" ? summary : null}
          </div>
        ) : (
          <div className="text-muted-foreground rounded-xl border border-dashed p-10 text-center text-sm">
            No plan yet. {version.status === "clarification_required" ? "Answer the clarification questions in Planning." : "Revise the requirement in Planning."}
          </div>
        )}
      </div>

      {version.status === "valid" && spec ? (
        <>
          <div id="stage-validation" role="tabpanel" hidden={stage !== "validation"}>
            <ValidationWorkspace
              key={`validation-${version.pipeline_id}-${version.version}`}
              pipelineId={version.pipeline_id}
              version={version.version}
              onSuggest={(text) => {
                setInstruction(text);
                setStage("plan");
                window.setTimeout(() => document.getElementById("revise-instruction")?.focus(), 50);
              }}
              onValidated={() => setValidationKey((k) => k + 1)}
            />
          </div>
          <div id="stage-code" role="tabpanel" hidden={stage !== "code"}>
            <CodeWorkspace key={`code-${version.pipeline_id}-${version.version}`} pipelineId={version.pipeline_id} version={version.version} />
          </div>
          <div id="stage-execution" role="tabpanel" hidden={stage !== "execution"}>
            <ExecutionWorkspace
              key={`execution-${version.pipeline_id}-${version.version}`}
              pipelineId={version.pipeline_id}
              version={version.version}
              plannedDatasetId={spec.source.type === "csv" ? spec.source.dataset_id : null}
              failurePolicy={version.failure_policy ?? null}
              refreshKey={validationKey}
            />
          </div>
        </>
      ) : null}

      {/* Versions & schedules */}
      <div id="stage-history" role="tabpanel" hidden={stage !== "history"} className="grid gap-5 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <Section title="Version history" icon={History} description="Every version is immutable. Revisions create a new version.">
          <ol className="relative space-y-1 before:absolute before:top-3 before:bottom-3 before:left-[15px] before:w-px before:bg-border">
            {versions.map((v) => (
              <li key={v.id}>
                <button
                  type="button"
                  onClick={() => onSelectVersion(v.version)}
                  className={cn("hover:bg-muted/50 relative flex w-full items-center justify-between gap-3 rounded-lg px-1 py-2 text-left transition-colors", v.version === version.version && "bg-primary/[0.06]")}
                  aria-current={v.version === version.version ? "true" : undefined}
                >
                  <span className="flex min-w-0 items-center gap-3">
                    <span className={cn("bg-card relative z-10 flex size-[30px] shrink-0 items-center justify-center rounded-full border text-xs font-semibold", v.version === version.version && "border-primary text-primary")}>
                      v{v.version}
                    </span>
                    <span className="text-muted-foreground min-w-0 truncate text-xs">
                      {formatDate(v.created_at)}
                      {v.revision_instruction ? ` · ${v.revision_instruction.slice(0, 60)}` : ""}
                    </span>
                  </span>
                  <span className="flex shrink-0 items-center gap-1">
                    {v.requires_review ? <span className="bg-warning/15 rounded-md px-1.5 py-0.5 text-xs font-medium text-[oklch(0.48_0.12_65)] dark:text-warning">Review</span> : null}
                    <StatusBadge status={v.status} />
                  </span>
                </button>
              </li>
            ))}
          </ol>
        </Section>
        <Section title="Operations" icon={CalendarClock} description="Schedules, run history and lineage for this pipeline live in the Operations Center.">
          <ul className="space-y-2">
            {[
              { href: `/operations?tab=executions&pipeline_id=${version.pipeline_id}`, label: "Run history", hint: "Every execution of this pipeline, with metrics", icon: Play },
              { href: `/operations?tab=schedules&pipeline_id=${version.pipeline_id}`, label: "Schedules", hint: "Create or manage schedules (approval required)", icon: CalendarClock },
              { href: `/operations?tab=lineage&kind=pipeline&id=${version.pipeline_id}`, label: "Lineage", hint: "Inputs, versions, runs and outputs", icon: GitBranch },
              { href: `/operations?tab=quality&pipeline_id=${version.pipeline_id}`, label: "Quality", hint: "Rejection trends and schema changes", icon: ShieldCheck },
            ].map((l) => (
              <li key={l.label}>
                <Link href={l.href} className="group/op hover:border-primary/40 hover:bg-primary/[0.03] flex items-center gap-3 rounded-lg border p-3 transition-colors">
                  <l.icon className="text-primary size-4 shrink-0" aria-hidden />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium">{l.label}</span>
                    <span className="text-muted-foreground block text-xs">{l.hint}</span>
                  </span>
                  <ArrowRight className="text-muted-foreground size-3.5 transition-transform group-hover/op:translate-x-0.5" aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
        </Section>
      </div>
    </div>
  );
}
