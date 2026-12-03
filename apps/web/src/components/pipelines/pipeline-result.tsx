"use client";

import { useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  CircleHelp,
  Copy,
  Database,
  FileJson,
  Loader2,
  RefreshCw,
  XCircle,
} from "lucide-react";

import { ClarificationForm } from "@/components/pipelines/clarification-form";
import { CodeWorkspace } from "@/components/pipelines/code-workspace";
import { ExecutionWorkspace } from "@/components/pipelines/execution-workspace";
import { FailurePolicySection } from "@/components/pipelines/failure-policy";
import { ValidationWorkspace } from "@/components/pipelines/validation-workspace";
import { policyInfo } from "@/lib/quality";
import { PlanningProgress, usePlanningTimer } from "@/components/pipelines/plan-form";
import { endpointLabel } from "@/components/pipelines/source-inputs";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import {
  revisePipeline,
  type Finding,
  type PipelineSpec,
  type PipelineVersion,
  type PlanResponse,
  type PlanStatus,
  type SpecStep,
} from "@/lib/api/pipelines";
import { formatDate, formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

const OP_LABELS: Record<string, string> = {
  select_columns: "Select columns",
  rename_columns: "Rename columns",
  remove_duplicates: "Remove duplicates",
  handle_missing: "Handle missing values",
  cast_types: "Cast types",
  trim_whitespace: "Trim whitespace",
  filter_rows: "Filter rows",
  validate_not_null: "Validate not null",
  validate_range: "Validate range",
  validate_unique: "Validate unique",
  validate_allowed_values: "Validate allowed values",
};

const STATUS: Record<PlanStatus, { label: string; className: string; icon: typeof CheckCircle2 }> = {
  valid: { label: "Structurally valid", className: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400", icon: CheckCircle2 },
  invalid: { label: "Failed validation", className: "bg-destructive/10 text-destructive", icon: XCircle },
  clarification_required: { label: "Needs clarification", className: "bg-amber-500/10 text-amber-700 dark:text-amber-400", icon: CircleHelp },
  unsupported: { label: "Not supported", className: "bg-muted text-muted-foreground", icon: XCircle },
};

function list(value: unknown): string {
  return Array.isArray(value) ? value.map((v) => JSON.stringify(v)).join(", ") : JSON.stringify(value);
}

/** Human-readable one-liner for a step's typed parameters. */
export function describeStep(step: SpecStep): string {
  const p = step.params;
  switch (step.op) {
    case "select_columns":
    case "trim_whitespace":
      return `Columns: ${list(p.columns)}`;
    case "rename_columns":
      return Object.entries((p.mapping as Record<string, string>) ?? {})
        .map(([a, b]) => `${a} → ${b}`)
        .join(", ");
    case "remove_duplicates":
      return `By ${p.subset ? list(p.subset) : "all columns"}, keep ${String(p.keep ?? "first")}`;
    case "handle_missing":
      return `${list(p.columns)}: ${String(p.strategy)}${p.value !== undefined && p.value !== null ? ` = ${JSON.stringify(p.value)}` : ""}`;
    case "cast_types":
      return `${Object.entries((p.casts as Record<string, string>) ?? {})
        .map(([c, t]) => `${c} → ${t}`)
        .join(", ")} (on error: ${String(p.on_error ?? "reject_row")})`;
    case "filter_rows":
      return ((p.conditions as { column: string; operator: string; value?: unknown }[]) ?? [])
        .map((c) => `${c.column} ${c.operator}${c.value !== undefined ? ` ${JSON.stringify(c.value)}` : ""}`)
        .join(` ${String(p.combine ?? "and")} `);
    case "validate_not_null":
    case "validate_unique":
      return `${list(p.columns)} (on failure: ${String(p.on_failure ?? "reject_row")})`;
    case "validate_range":
      return `${String(p.column)} in [${p.min ?? "−∞"}, ${p.max ?? "∞"}] (on failure: ${String(p.on_failure ?? "reject_row")})`;
    case "validate_allowed_values":
      return `${String(p.column)} ∈ {${list(p.values)}} (on failure: ${String(p.on_failure ?? "reject_row")})`;
    default:
      return JSON.stringify(p);
  }
}

function StatusBadge({ status }: { status: PlanStatus }) {
  const s = STATUS[status];
  const Icon = s.icon;
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium", s.className)}>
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
        <li key={`${f.code}-${i}`} className="flex gap-2 text-sm">
          {f.severity === "error" ? (
            <XCircle className="text-destructive mt-0.5 size-4 shrink-0" aria-label="Error" />
          ) : (
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-600" aria-label="Warning" />
          )}
          <div className="min-w-0">
            <p className="break-words">{f.message}</p>
            <p className="text-muted-foreground font-mono text-[11px]">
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

function Workflow({ spec, citedSteps }: { spec: PipelineSpec; citedSteps: Map<string, StepPolicyBadge[]> }) {
  return (
    <ol className="space-y-0">
      <li className="flex gap-3">
        <div className="flex flex-col items-center">
          <span className="bg-muted flex size-7 items-center justify-center rounded-full">
            <Database className="size-3.5" aria-hidden />
          </span>
          <span className="bg-border w-px flex-1" aria-hidden />
        </div>
        <div className="pb-4 text-sm">
          <p className="font-medium">{spec.source.type === "csv" ? "Read dataset" : "Schema-only source"}</p>
          <p className="text-muted-foreground text-xs">
            {spec.schema.columns.length} columns ·{" "}
            {spec.source.type === "csv"
              ? `CSV · dataset ${spec.source.dataset_id.slice(0, 8)}…`
              : `${spec.source.schema_name} · ${spec.source.origin === "metadata_file" ? "metadata file" : "manual schema"} · must be bound to a dataset before execution`}
          </p>
        </div>
      </li>
      {spec.steps.map((step, index) => (
        <li key={step.id} className="flex gap-3">
          <div className="flex flex-col items-center">
            <span className="bg-primary text-primary-foreground flex size-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold tabular-nums">
              {index + 1}
            </span>
            <span className="bg-border w-px flex-1" aria-hidden />
          </div>
          <div className="min-w-0 pb-4">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-sm font-medium">{OP_LABELS[step.op] ?? step.op}</p>
              <code className="text-muted-foreground text-[11px]">{step.id}</code>
              {(citedSteps.get(step.id) ?? []).map((b) => (
                <Badge key={b.sourceId} variant="outline" className="text-[10px]" title={b.requirements.join(" · ")}>
                  <BookOpen className="size-3" aria-hidden /> Policy {b.sourceId}
                  {b.requirements.length > 1 ? ` ×${b.requirements.length}` : ""}
                </Badge>
              ))}
            </div>
            <p className="text-muted-foreground mt-0.5 text-xs break-words">{describeStep(step)}</p>
          </div>
        </li>
      ))}
      <li className="flex gap-3">
        <span className="bg-muted flex size-7 items-center justify-center rounded-full">
          <Database className="size-3.5" aria-hidden />
        </span>
        <div className="text-sm">
          <p className="font-medium">Write output</p>
          <p className="text-muted-foreground text-xs">
            {spec.output.type === "managed_dataset"
              ? `New workspace dataset "${spec.output.dataset_name}"`
              : `Postgres ${spec.output.connection_id}: ${spec.output.schema}.${spec.output.table} (${spec.output.mode})`}
            {" · "}
            {"max_rejected_ratio" in spec.quality
              ? `fails above ${(spec.quality.max_rejected_ratio * 100).toFixed(2)}% rejected rows (spec 1.0)`
              : (policyInfo(spec.quality.failure_policy)?.label ?? spec.quality.failure_policy) +
                (spec.quality.rejection_threshold_percent != null
                  ? ` (${spec.quality.rejection_threshold_percent}%)`
                  : "")}
          </p>
        </div>
      </li>
    </ol>
  );
}

function JsonViewer({ value }: { value: unknown }) {
  const [copied, setCopied] = useState(false);
  const text = JSON.stringify(value, null, 2);
  return (
    <div className="relative">
      <Button
        variant="outline"
        size="sm"
        className="absolute top-2 right-2"
        onClick={async () => {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        }}
      >
        <Copy className="size-3.5" aria-hidden />
        {copied ? "Copied" : "Copy"}
      </Button>
      <pre className="bg-muted/40 max-h-[28rem] overflow-auto rounded-md border p-3 font-mono text-xs leading-relaxed">
        {text}
      </pre>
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
  return (
    <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
      <div>
        <dt className="text-muted-foreground text-xs">Model calls</dt>
        <dd className="font-medium tabular-nums">
          {calls}
          {calls === 0 && t.deterministic ? " (deterministic)" : ""}
        </dd>
      </div>
      <div>
        <dt className="text-muted-foreground text-xs">Inference tokens</dt>
        <dd className="font-medium">{tokenUsage(t)}</dd>
      </div>
      <div>
        <dt className="text-muted-foreground text-xs">Total time</dt>
        <dd className="font-medium tabular-nums">{formatDuration(timings?.total_ms ?? t.duration_ms)}</dd>
      </div>
      <div>
        <dt className="text-muted-foreground text-xs">Breakdown</dt>
        <dd className="text-xs tabular-nums">
          Analysis {timings ? (timings.analysis_ms == null ? "not run" : formatDuration(timings.analysis_ms)) : "not measured"}
          {" · "}Inference {calls === 0 ? "0 ms (none)" : formatDuration(t.inference_ms ?? null)}
          {" · "}Planner {formatDuration(t.duration_ms)}
        </dd>
      </div>
      <div>
        <dt className="text-muted-foreground text-xs">Policy sources</dt>
        <dd className="font-medium tabular-nums">{t.policy_sources ?? 0}</dd>
      </div>
      {t.coverage ? (
        <div className="col-span-2 sm:col-span-4">
          <dt className="text-muted-foreground text-xs">Your decisions</dt>
          <dd className="text-xs">
            {t.coverage.accepted} applied, {t.coverage.retained} column(s) kept, {t.coverage.rejected} operation(s)
            rejected —{" "}
            {t.coverage.represented
              ? "all verified in the plan"
              : `not represented: ${t.coverage.violations.join(", ")}`}
            {t.coverage.corrected.length ? ` (corrected deterministically: ${t.coverage.corrected.join(", ")})` : ""}.
          </dd>
        </div>
      ) : null}
      {t.llm_context && (t.inference_calls ?? 0) === 0 ? (
        <div className="col-span-2 sm:col-span-4">
          <dt className="text-muted-foreground text-xs">Sent to the model</dt>
          <dd className="text-xs">Nothing: no model call was made for this version.</dd>
        </div>
      ) : t.llm_context ? (
        <div className="col-span-2 sm:col-span-4">
          <dt className="text-muted-foreground text-xs">Sent to the model</dt>
          <dd className="text-xs">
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

export function PipelineResult({
  version,
  versions,
  latestVersion,
  onSelectVersion,
  onRevised,
}: {
  version: PipelineVersion;
  versions: PipelineVersion[];
  latestVersion: number;
  onSelectVersion: (version: number) => void;
  onRevised: (result: PlanResponse) => void;
}) {
  const [tab, setTab] = useState<"workflow" | "json">("workflow");
  const [instruction, setInstruction] = useState("");
  const [revising, setRevising] = useState(false);
  const [validationKey, setValidationKey] = useState(0);
  const [reviseError, setReviseError] = useState<unknown>(null);
  const seconds = usePlanningTimer(revising);
  const spec = version.status === "valid" ? (version.spec as unknown as PipelineSpec | null) : null;
  const citedSteps = citationsByStep(version.policy_citations);
  const errors = version.findings.filter((f) => f.severity === "error");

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

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle className="font-mono text-base">
              {spec?.metadata.name ?? `Version ${version.version}`}
            </CardTitle>
            <StatusBadge status={version.status} />
            {version.requires_review ? (
              <span className="inline-flex items-center gap-1 rounded-md bg-amber-500/10 px-2 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-400">
                <CircleHelp className="size-3.5" aria-hidden />
                Review required
              </span>
            ) : null}
            <Badge variant="outline">v{version.version}</Badge>
          </div>
          <CardDescription className="space-y-1">
            <span className="block">{spec?.metadata.description || version.requirement}</span>
            {version.status === "valid" ? (
              <span className="block text-xs">
                Checked: allowlisted operations, columns at every step, types, destination and that
                citations point at the sources provided. Requirement and policy
                compliance is checked by Validation &amp; readiness below.
              </span>
            ) : null}
            {version.requires_review ? (
              <span role="note" className="block text-xs font-medium text-amber-700 dark:text-amber-400">
                This revision removes or weakens a step that implemented a cited policy requirement in
                version {String(version.planning.mandatory_baseline_version ?? "")}. It must be reviewed
                before approval; see the policy_constraint_weakened findings.
              </span>
            ) : null}
            <span className="block text-xs">
              {version.source_kind === "schema" ? "Schema-only source" : "Dataset"}{" "}
              <strong>{version.dataset_snapshot.name}</strong> · {formatDate(version.created_at)}
              {version.spec_hash ? (
                <>
                  {" · "}hash <code>{version.spec_hash.slice(0, 12)}</code>
                </>
              ) : null}
            </span>
            {version.revision_instruction ? (
              <span className="block text-xs">Revision: “{version.revision_instruction}”</span>
            ) : null}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          <Trace version={version} />

          {version.status === "clarification_required" ? (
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
          ) : null}

          {version.status === "unsupported" ? (
            <div className="bg-muted/40 rounded-lg border p-4 text-sm">
              <p className="font-medium">This requirement needs operations the planner does not support.</p>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {(version.planning.unsupported_reasons ?? []).map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
              <p className="text-muted-foreground mt-2 text-xs">
                Supported: column selection and renaming, deduplication, missing values, type casts,
                trimming, row filters and validations. Revise the requirement below.
              </p>
            </div>
          ) : null}

          {version.status === "invalid" ? (
            <div className="border-destructive/20 bg-destructive/5 rounded-lg border p-4 text-sm">
              <p className="font-medium">
                The model&apos;s plan failed validation after {version.planning.inference_calls ?? 0} attempt(s)
                and was not saved as a valid plan.
              </p>
              <p className="text-muted-foreground text-xs">
                {version.planning.stop_reason === "repeated_identical_output"
                  ? "Planning stopped early because the model repeated the same invalid plan. "
                  : ""}
                Review the findings, then revise the requirement or add details below.
              </p>
            </div>
          ) : null}

          {version.planning.deterministic ? (
            <p className="text-muted-foreground text-xs">
              Built directly from your answers: no model call was needed.
            </p>
          ) : null}

          {spec && (spec.assumptions.length > 0 || spec.warnings.length > 0) ? (
            <div className="grid gap-4 sm:grid-cols-2">
              {spec.assumptions.length > 0 ? (
                <div>
                  <p className="text-muted-foreground mb-1 text-xs font-medium tracking-wide uppercase">
                    Assumptions (not policy)
                  </p>
                  <ul className="list-disc space-y-1 pl-5 text-sm">
                    {spec.assumptions.map((a) => (
                      <li key={a}>{a}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {spec.warnings.length > 0 ? (
                <div>
                  <p className="text-muted-foreground mb-1 text-xs font-medium tracking-wide uppercase">
                    Warnings
                  </p>
                  <ul className="list-disc space-y-1 pl-5 text-sm">
                    {spec.warnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : null}
        </CardContent>
      </Card>

      {version.status === "valid" && version.failure_policy ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Data quality &amp; failure policy</CardTitle>
            <CardDescription>
              Row-level outcomes come from each step&apos;s on_failure / on_error; this policy decides whether the run
              succeeds, warns or fails. Operation-level fail_pipeline always stops the run.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <FailurePolicySection
              key={`policy-${version.pipeline_id}-${version.version}`}
              version={version}
              onRevised={onRevised}
            />
          </CardContent>
        </Card>
      ) : null}

      {version.status === "valid" && spec ? (
        <ValidationWorkspace
          key={`validation-${version.pipeline_id}-${version.version}`}
          pipelineId={version.pipeline_id}
          version={version.version}
          onSuggest={(text) => {
            setInstruction(text);
            document.getElementById("revise-instruction")?.focus();
          }}
          onValidated={() => setValidationKey((k) => k + 1)}
        />
      ) : null}

      {version.status === "valid" && spec ? (
        <ExecutionWorkspace
          key={`execution-${version.pipeline_id}-${version.version}`}
          pipelineId={version.pipeline_id}
          version={version.version}
          plannedDatasetId={spec.source.type === "csv" ? spec.source.dataset_id : null}
          failurePolicy={version.failure_policy ?? null}
          refreshKey={validationKey}
        />
      ) : null}

      {version.status === "valid" && spec ? (
        <CodeWorkspace key={`code-${version.pipeline_id}-${version.version}`} pipelineId={version.pipeline_id} version={version.version} />
      ) : null}

      {version.spec ? (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-3">
            <CardTitle className="text-base">{spec ? "Transformation workflow" : "Rejected draft"}</CardTitle>
            <div className="flex gap-1" role="tablist" aria-label="Plan view">
              {spec ? (
                <Button size="sm" variant={tab === "workflow" ? "default" : "outline"} onClick={() => setTab("workflow")} role="tab" aria-selected={tab === "workflow"}>
                  Workflow
                </Button>
              ) : null}
              <Button size="sm" variant={tab === "json" || !spec ? "default" : "outline"} onClick={() => setTab("json")} role="tab" aria-selected={tab === "json" || !spec}>
                <FileJson className="size-3.5" aria-hidden />
                JSON
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            {spec && tab === "workflow" ? <Workflow spec={spec} citedSteps={citedSteps} /> : <JsonViewer value={version.spec} />}
          </CardContent>
        </Card>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Structural checks (planning)</CardTitle>
            <CardDescription>
              {version.status === "clarification_required" || version.status === "unsupported"
                ? "No plan to validate yet."
                : errors.length > 0
                  ? `${errors.length} blocking error(s).`
                  : version.requires_review
                    ? "No blocking errors; human review required (see warnings)."
                    : "Schema, operation and allowlist checks passed."}{" "}
              {version.status === "valid"
                ? "This proves structure only — requirement coverage, policy compliance and readiness are decided by Validation & readiness."
                : ""}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Findings findings={version.findings} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Policy citations</CardTitle>
            <CardDescription>Requirements stated in your indexed documents or policy notes.</CardDescription>
          </CardHeader>
          <CardContent>
            {version.policy_citations.length === 0 ? (
              <p className="text-muted-foreground text-sm">No policy requirements were cited.</p>
            ) : (
              <ul className="space-y-3">
                {version.policy_citations.map((c, i) => (
                  <li key={`${c.source_id}-${i}`} className="rounded-md border p-3 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="outline">{c.source_id}</Badge>
                      <span className="font-medium">{c.document_name}</span>
                      <Badge variant="secondary" className="text-[10px]">
                        {c.origin === "provided" ? "Policy note" : "Document"}
                      </Badge>
                      {c.section ? <span className="text-muted-foreground text-xs">{c.section}</span> : null}
                    </div>
                    <p className="mt-1.5">{c.requirement}</p>
                    <blockquote className="text-muted-foreground mt-1.5 border-l-2 pl-2 text-xs whitespace-pre-line">
                      {c.excerpt.length > 400 ? `${c.excerpt.slice(0, 400)}…` : c.excerpt}
                    </blockquote>
                    {c.applied_in_steps.length ? (
                      <p className="text-muted-foreground mt-1.5 text-xs">
                        Applied in: {c.applied_in_steps.join(", ")}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Revise</CardTitle>
            <CardDescription>
              Creates version {latestVersion + 1} from version {latestVersion}. Earlier versions stay unchanged.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form className="space-y-3" onSubmit={revise}>
              <Textarea
                rows={3}
                maxLength={4000}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder={
                  version.status === "clarification_required"
                    ? "Answer the questions above to continue."
                    : "e.g. Also trim whitespace in the country column."
                }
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
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Version history</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="divide-y text-sm">
              {versions.map((v) => (
                <li key={v.id}>
                  <button
                    type="button"
                    onClick={() => onSelectVersion(v.version)}
                    className={cn(
                      "hover:bg-muted/50 flex w-full items-center justify-between gap-3 rounded px-2 py-2 text-left",
                      v.version === version.version && "bg-muted",
                    )}
                    aria-current={v.version === version.version ? "true" : undefined}
                  >
                    <span className="min-w-0">
                      <span className="font-medium">v{v.version}</span>{" "}
                      <span className="text-muted-foreground text-xs">
                        {formatDate(v.created_at)}
                        {v.revision_instruction ? ` · ${v.revision_instruction.slice(0, 60)}` : ""}
                      </span>
                    </span>
                    <span className="flex shrink-0 items-center gap-1">
                      {v.requires_review ? (
                        <span className="rounded-md bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-400">
                          Review
                        </span>
                      ) : null}
                      <StatusBadge status={v.status} />
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
