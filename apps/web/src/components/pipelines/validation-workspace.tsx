"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, CircleSlash, Loader2, RefreshCw, ShieldCheck, XCircle } from "lucide-react";

import { ValidationErrors } from "@/components/pipelines/source-inputs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { resolveFinding } from "@/lib/api/executions";
import {
  getValidation,
  validateVersion,
  type CoverageItem,
  type ValidationIssue,
  type ValidationOutcome,
  type ValidationResponse,
} from "@/lib/api/validation";
import { cn } from "@/lib/utils";

export const OUTCOME_LABELS: Record<ValidationOutcome, { label: string; tone: string; text: string }> = {
  ready_for_approval: {
    label: "Ready for human approval",
    tone: "border-emerald-600/40 text-emerald-700 dark:text-emerald-400",
    text: "Every check passed. A person still has to approve it in Execution below before it can run.",
  },
  review_required: {
    label: "Review required",
    tone: "border-amber-600/40 text-amber-700 dark:text-amber-400",
    text: "No proven error, but a person must confirm the items below before approval.",
  },
  validation_failed: {
    label: "Validation failed",
    tone: "border-destructive/50 text-destructive",
    text: "At least one blocking issue was proven. Revise the plan.",
  },
  insufficient_evidence: {
    label: "Insufficient evidence",
    tone: "border-amber-600/40 text-amber-700 dark:text-amber-400",
    text: "No executable target could be tested, so behaviour is unverified.",
  },
  unsupported: {
    label: "Unsupported",
    tone: "border-destructive/50 text-destructive",
    text: "No target can implement this plan faithfully.",
  },
};

const CHECKS: { key: string; label: string }[] = [
  { key: "structurally_valid", label: "Structurally valid" },
  { key: "requirements_satisfied", label: "Requirements satisfied" },
  { key: "policy_checks_passed", label: "Policy checks passed" },
  { key: "semantic_checks_passed", label: "No proven semantic errors" },
  { key: "synthetic_tests_passed", label: "Synthetic tests passed" },
  { key: "ready_for_human_approval", label: "Ready for human approval" },
];

const STATUS_TONE: Record<string, string> = {
  satisfied: "text-emerald-700 dark:text-emerald-400",
  partially_satisfied: "text-amber-700 dark:text-amber-400",
  violated: "text-destructive",
  ambiguous: "text-amber-700 dark:text-amber-400",
  not_verifiable: "text-muted-foreground",
  unsupported: "text-muted-foreground",
};

/** Stable React keys for coverage items. Reports from validator 1.2.2 on give every constraint
 * a unique id; older stored reports could repeat one (for example REQ-1 for two different
 * clarification answers), so the key also carries the constraint's provenance and content,
 * and only a truly identical repeat gets an occurrence suffix. */
export function coverageKeys(items: CoverageItem[]): string[] {
  const seen = new Map<string, number>();
  return items.map(({ constraint: c }) => {
    const base = [c.id, c.source, c.source_ref ?? "", c.kind, c.columns.join(","), JSON.stringify(c.params ?? {}), c.text].join("|");
    const count = (seen.get(base) ?? 0) + 1;
    seen.set(base, count);
    return count === 1 ? base : `${base}#${count}`;
  });
}

function Coverage({ items, empty }: { items: CoverageItem[]; empty: string }) {
  if (!items.length) return <p className="text-muted-foreground text-xs">{empty}</p>;
  const keys = coverageKeys(items);
  const idCounts = new Map<string, number>();
  for (const item of items) idCounts.set(item.constraint.id, (idCounts.get(item.constraint.id) ?? 0) + 1);
  return (
    <ul className="divide-y rounded-md border text-sm">
      {items.map((item, n) => (
        <li key={keys[n]} className="space-y-1 p-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className={cn("text-xs font-medium", STATUS_TONE[item.status])}>{item.status.replace(/_/g, " ")}</span>
            <code className="text-muted-foreground text-[11px]">{item.constraint.id}</code>
            {(idCounts.get(item.constraint.id) ?? 0) > 1 ? (
              <span className="text-muted-foreground text-[10px]" title="Reports from earlier validator versions could reuse an identifier. Re-run validation to assign unique identifiers.">
                (identifier repeated in this older report)
              </span>
            ) : null}
            <span className="text-xs">{item.constraint.kind.replace(/_/g, " ")}</span>
            {item.constraint.columns.length ? (
              <span className="text-muted-foreground text-xs">{item.constraint.columns.join(", ")}</span>
            ) : null}
            {item.constraint.modality !== "requested" ? (
              <Badge variant="outline" className="text-[10px]">
                {item.constraint.modality}
              </Badge>
            ) : null}
          </div>
          <p className="text-xs">{item.message}</p>
          <details className="text-xs">
            <summary className="text-muted-foreground cursor-pointer">Evidence</summary>
            <p className="mt-1">
              Source ({item.constraint.source}
              {item.constraint.source_ref ? ` ${item.constraint.source_ref}` : ""}): “{item.constraint.text}”
            </p>
            {item.constraint.ambiguity ? <p>Interpretation note: {item.constraint.ambiguity}</p> : null}
            <p>Plan evidence: {item.evidence.length ? item.evidence.join(", ") : "none"}</p>
          </details>
        </li>
      ))}
    </ul>
  );
}

function Resolve({ issue, onResolve }: { issue: ValidationIssue; onResolve: (fingerprint: string, note: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  if (!issue.resolvable || !issue.fingerprint) return null;
  if (!open) {
    return (
      <Button type="button" variant="ghost" size="sm" className="mt-1 h-7 px-2 text-xs" onClick={() => setOpen(true)}>
        Confirm as reviewer…
      </Button>
    );
  }
  const fingerprint = issue.fingerprint;
  return (
    <div className="mt-2 space-y-1">
      <Label htmlFor={`resolve-${fingerprint}`} className="text-xs">
        Reviewer confirmation (recorded with your name; the plan is not changed)
      </Label>
      <Textarea id={`resolve-${fingerprint}`} value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={1000} className="text-xs" placeholder="e.g. Confirmed: Unit_Price and Unit_Cost are the financial values to preserve." />
      <Button
        type="button"
        size="sm"
        className="h-7 text-xs"
        disabled={busy || note.trim().length < 3}
        onClick={() => {
          setBusy(true);
          void onResolve(fingerprint, note.trim()).finally(() => setBusy(false));
        }}
      >
        {busy ? <Loader2 className="size-3 animate-spin" aria-hidden /> : null} Record and re-validate
      </Button>
    </div>
  );
}

function Issues({
  issues,
  onSuggest,
  onResolve,
}: {
  issues: ValidationIssue[];
  onSuggest?: (text: string) => void;
  onResolve?: (fingerprint: string, note: string) => Promise<void>;
}) {
  if (!issues.length) return <p className="text-muted-foreground text-xs">None.</p>;
  return (
    <ul className="space-y-2 text-sm">
      {issues.map((i, n) => (
        <li key={`${i.code}-${n}`} className="rounded-md border p-2">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="text-[10px]">
              {i.layer}
            </Badge>
            <code className="text-muted-foreground text-[11px]">{i.code}</code>
          </div>
          <p className="mt-1 text-xs">{i.message}</p>
          {i.suggestion && onSuggest ? (
            <Button type="button" variant="ghost" size="sm" className="mt-1 h-7 px-2 text-xs" onClick={() => onSuggest(i.suggestion ?? "")}>
              Use as revision instruction
            </Button>
          ) : null}
          {onResolve ? <Resolve issue={i} onResolve={onResolve} /> : null}
        </li>
      ))}
    </ul>
  );
}

/** M5 validation workspace for one valid version. `onSuggest` pre-fills the revise form. */
export function ValidationWorkspace({
  pipelineId,
  version,
  onSuggest,
  onValidated,
}: {
  pipelineId: string;
  version: number;
  onSuggest?: (instruction: string) => void;
  onValidated?: () => void;
}) {
  const [data, setData] = useState<ValidationResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    const controller = new AbortController();
    getValidation(pipelineId, version, controller.signal)
      .then(setData)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [pipelineId, version]);

  async function run(refresh: boolean) {
    setRunning(true);
    setError(null);
    try {
      setData(await validateVersion(pipelineId, version, refresh));
      onValidated?.();
    } catch (err) {
      setError(err);
    } finally {
      setRunning(false);
    }
  }

  async function resolve(fingerprint: string, note: string) {
    setError(null);
    try {
      await resolveFinding(pipelineId, version, fingerprint, note);
      await run(true);
    } catch (err) {
      setError(err);
    }
  }

  const report = data?.report;
  const outcome = data ? OUTCOME_LABELS[data.outcome] : null;
  const blocking = report?.issues.filter((i) => i.severity === "blocking") ?? [];
  const review = report?.issues.filter((i) => i.severity === "review") ?? [];
  const warnings = report?.issues.filter((i) => i.severity === "warning" || i.severity === "info") ?? [];
  const req = report?.summary.requirements;

  return (
    <Card aria-label="Validation and readiness">
      <CardHeader className="flex flex-row items-start justify-between gap-3">
        <div className="space-y-1">
          <CardTitle className="flex items-center gap-2 text-base">
            <ShieldCheck className="size-4" aria-hidden /> Validation &amp; readiness
          </CardTitle>
          <CardDescription>
            Checks requirements, cited policies, semantics and the compiled code (synthetic data only, no model call).
            Readiness is not approval: approve and run the pipeline in the Execution section below.
          </CardDescription>
        </div>
        <Button type="button" size="sm" variant={data ? "outline" : "default"} onClick={() => run(Boolean(data))} disabled={running || loading}>
          {running ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <RefreshCw className="size-4" aria-hidden />}
          {data ? "Re-run validation" : "Validate"}
        </Button>
      </CardHeader>
      <CardContent className="space-y-4">
        {error ? <ValidationErrors error={error} fallback="Validation failed to run." /> : null}
        {loading ? <p className="text-muted-foreground text-sm">Loading…</p> : null}
        {!loading && !data && !running ? (
          <p className="text-muted-foreground text-sm">
            Advanced validation has not been run for this version. Passing the structural checks does not mean the
            plan meets your requirements or policies, and it is not ready for approval until validated.
          </p>
        ) : null}
        {running ? (
          <p role="status" className="text-muted-foreground text-sm">
            Validating: extracting requirements, checking policies, running synthetic tests…
          </p>
        ) : null}
        {data && report && outcome ? (
          <>
            <div className={cn("rounded-lg border p-3", outcome.tone)} role="status">
              <p className="flex items-center gap-2 text-sm font-semibold">
                {data.ready ? <CheckCircle2 className="size-4" aria-hidden /> : data.outcome === "validation_failed" || data.outcome === "unsupported" ? <XCircle className="size-4" aria-hidden /> : <AlertTriangle className="size-4" aria-hidden />}
                {outcome.label}
              </p>
              <p className="text-foreground mt-1 text-xs">{outcome.text}</p>
              {data.stale ? (
                <p className="text-destructive mt-1 text-xs font-medium">
                  Stale: {data.stale_reasons.join("; ")}. This report no longer authorises anything — re-run validation.
                </p>
              ) : null}
              <p className="text-muted-foreground mt-1 text-[11px]">
                Validator {data.validator_version} · compiler {data.compiler_version} · spec {data.spec_hash.slice(0, 12)} ·{" "}
                {report.metrics.model_calls} model calls · {Math.round(report.metrics.duration_ms)} ms
              </p>
            </div>

            <ul className="grid gap-2 sm:grid-cols-3" aria-label="Checks">
              {CHECKS.map((c) => (
                <li key={c.key} className="flex items-center gap-2 text-xs">
                  {report.checks[c.key] ? (
                    <CheckCircle2 className="size-3.5 text-emerald-600" aria-hidden />
                  ) : (
                    <CircleSlash className="text-muted-foreground size-3.5" aria-hidden />
                  )}
                  <span>
                    {c.label}: <span className="font-medium">{report.checks[c.key] ? "yes" : "no"}</span>
                  </span>
                </li>
              ))}
            </ul>

            <section className="space-y-2">
              <h3 className="text-sm font-medium">Blocking issues ({blocking.length})</h3>
              <Issues issues={blocking} onSuggest={onSuggest} />
              <h3 className="text-sm font-medium">Needs review ({review.length})</h3>
              {review.length ? (
                <p className="text-muted-foreground text-xs">
                  {review.filter((i) => i.resolvable).length} can be confirmed by a reviewer (Confirm as reviewer);{" "}
                  {review.filter((i) => !i.resolvable).length} need a revision of the plan. Blocking issues always need a revision.
                </p>
              ) : null}
              <Issues issues={review} onSuggest={onSuggest} onResolve={resolve} />
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-medium">
                Requirement coverage
                {req ? (
                  <span className="text-muted-foreground ml-2 text-xs font-normal">
                    {req.total} extracted · {req.satisfied ?? 0} satisfied · {req.violated ?? 0} violated ·{" "}
                    {(req.not_verifiable ?? 0) + (req.ambiguous ?? 0)} not verifiable/ambiguous
                  </span>
                ) : null}
              </h3>
              <Coverage items={report.requirements} empty="No checkable requirement was found in the text." />
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-medium">Policy compliance (cited excerpts and policy notes only)</h3>
              <Coverage items={report.policies} empty="No machine-checkable policy statement applies to this schema." />
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-medium">Target compatibility</h3>
              <ul className="divide-y rounded-md border text-xs" aria-label="Target compatibility">
                {Object.entries(report.targets).map(([target, t]) => (
                  <li key={target} className="space-y-1 p-2">
                    <span className="flex items-center gap-2">
                      {t.compatible ? (
                        <CheckCircle2 className="size-3.5 text-emerald-600" aria-hidden />
                      ) : (
                        <XCircle className="text-destructive size-3.5" aria-hidden />
                      )}
                      <span className="font-medium">{target}</span>
                      <span>{t.compatible ? "can compile" : "cannot compile this plan"}</span>
                    </span>
                    {t.problems.length ? (
                      <ul className="text-muted-foreground list-disc pl-6">
                        {[...new Set(t.problems)].map((p) => (
                          <li key={p}>{p}</li>
                        ))}
                      </ul>
                    ) : null}
                  </li>
                ))}
              </ul>
              <h3 className="text-sm font-medium">Synthetic tests</h3>
              <ul className="divide-y rounded-md border text-xs">
                {report.synthetic.runs.map((r) => (
                  <li key={r.target} className="flex flex-wrap items-center justify-between gap-2 p-2">
                    <span className="font-medium">{r.target}</span>
                    <span>
                      {r.status.replace(/_/g, " ")}
                      {r.fixtures.length
                        ? ` · ${r.fixtures.filter((f) => f.passed).length}/${r.fixtures.length} fixtures matched the oracle`
                        : ""}
                    </span>
                    {r.detail ? <span className="text-muted-foreground w-full">{r.detail}</span> : null}
                  </li>
                ))}
              </ul>
              <details className="text-xs">
                <summary className="text-muted-foreground cursor-pointer">Fixtures ({report.synthetic.fixtures.length})</summary>
                <ul className="mt-1 list-disc pl-5">
                  {report.synthetic.fixtures.map((f) => (
                    <li key={f.name}>
                      {f.name} ({f.rows} rows): {f.purpose}
                    </li>
                  ))}
                </ul>
              </details>
            </section>

            <section className="space-y-1 text-xs">
              <h3 className="text-sm font-medium">Impact</h3>
              <p>
                Columns {report.impact.columns.input} → {report.impact.columns.output}
                {report.impact.columns.removed.length ? `; removed: ${report.impact.columns.removed.join(", ")}` : ""}
                {report.impact.columns.retyped.length
                  ? `; retyped: ${report.impact.columns.retyped.map((r) => `${r.column} ${r.from}→${r.to}`).join(", ")}`
                  : ""}
                .
              </p>
              {report.impact.evidence_note ? <p className="text-muted-foreground">{report.impact.evidence_note}</p> : null}
              {report.impact.potential_rejection.map((r) => (
                <p key={`rej-${r.step}`}>
                  {r.step}: may reject rows — {r.estimate ?? "count unknown until the pipeline runs"}
                  {r.basis === "profile_estimate" ? " (estimate from the profiled dataset)" : ""}
                </p>
              ))}
              {report.impact.intentional_removal.map((r) => (
                <p key={`rm-${r.step}`}>
                  {r.step}: intentional {r.kind} (not counted as rejection)
                </p>
              ))}
              {report.impact.information_loss.map((r, n) => (
                <p key={`loss-${n}`}>Information loss: {r.detail}</p>
              ))}
              <p className="text-muted-foreground">Actual results: {report.impact.actual_results}.</p>
            </section>

            {warnings.length ? (
              <details className="text-xs">
                <summary className="cursor-pointer text-sm font-medium">Warnings and notes ({warnings.length})</summary>
                <div className="mt-2">
                  <Issues issues={warnings} onSuggest={onSuggest} />
                </div>
              </details>
            ) : null}
            <details className="text-xs">
              <summary className="text-muted-foreground cursor-pointer">Limitations</summary>
              <ul className="mt-1 list-disc pl-5">
                {report.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </details>
          </>
        ) : null}
      </CardContent>
    </Card>
  );
}
