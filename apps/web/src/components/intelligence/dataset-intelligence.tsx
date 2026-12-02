"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AlertTriangle, Ban, Lightbulb, Loader2, Sparkles } from "lucide-react";

import { BasisBadge, Disclosure, FindingDetails, RecommendationEvidence } from "@/components/intelligence/evidence";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { ApiError } from "@/lib/api/client";
import {
  getDatasetIntelligence,
  OBJECTIVES,
  type IntelligenceResponse,
  type Objective,
  type Recommendation,
} from "@/lib/api/intelligence";

const SEVERITY_ORDER = { high: 0, medium: 1, low: 2, info: 3 } as const;

/**
 * Dataset intelligence overview (M4.1): deterministic findings with their evidence basis and
 * coverage, and objective-aware recommendations. Read-only here; recommendations become
 * decisions in the Pipeline Builder, where nothing consequential is applied without approval.
 */
export function DatasetIntelligence({ datasetId }: { datasetId: string }) {
  const [objective, setObjective] = useState<Objective>("general_cleaning");
  const key = `${datasetId}:${objective}`;
  const [result, setResult] = useState<{ key: string; data: IntelligenceResponse | null; error: string | null }>({
    key: "",
    data: null,
    error: null,
  });

  useEffect(() => {
    const controller = new AbortController();
    getDatasetIntelligence(datasetId, objective, controller.signal)
      .then((data) => setResult({ key, data, error: null }))
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setResult((prev) => ({
            key,
            data: prev.data,
            error: err instanceof ApiError ? err.message : "The analysis could not be loaded.",
          }));
        }
      });
    return () => controller.abort();
  }, [datasetId, objective, key]);

  const loading = result.key !== key;
  const { data } = result;
  const error = loading ? null : result.error;

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="text-sm font-medium">Data intelligence</p>
          <p className="text-muted-foreground text-xs">
            Deterministic analysis inside DataPilot. No model call; nothing here is sent to an AI provider.
          </p>
        </div>
        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">Objective</span>
          <select
            value={objective}
            onChange={(e) => setObjective(e.target.value as Objective)}
            aria-label="Business objective"
            className="border-input bg-background h-8 rounded-md border px-2 text-sm"
          >
            {OBJECTIVES.filter((o) => o.value !== "custom").map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {loading && !data ? (
        <div className="text-muted-foreground flex items-center justify-center gap-2 p-10 text-sm">
          <Loader2 className="text-primary size-5 animate-spin" aria-hidden />
          Analysing the dataset (bounded; usually a few seconds)…
        </div>
      ) : error ? (
        <div role="alert" className="border-destructive/20 bg-destructive/5 text-destructive rounded-lg border p-4 text-xs">
          <p className="font-medium">Analysis unavailable</p>
          <p className="mt-1">{error}</p>
        </div>
      ) : data ? (
        <Overview data={data} refreshing={loading} />
      ) : null}
    </div>
  );
}

function Overview({ data, refreshing }: { data: IntelligenceResponse; refreshing: boolean }) {
  const { report } = data;
  const findings = [...report.findings].sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]);
  const actionable = data.recommendations.filter((r) => r.kind === "transformation" && r.supported);
  const unsupported = data.recommendations.filter((r) => !r.supported);
  const advisories = data.recommendations.filter((r) => r.kind === "advisory");
  return (
    <div className={refreshing ? "opacity-60 transition-opacity" : undefined}>
      <Card>
        <CardContent className="grid grid-cols-2 gap-3 pt-4 text-xs sm:grid-cols-4">
          <Stat label="Rows analysed" value={`${report.rows_analyzed.toLocaleString()}${report.rows_total != null ? ` of ${report.rows_total.toLocaleString()}` : ""}`} />
          <Stat label="Coverage" value={report.sampled ? "Sample" : "All rows"} />
          <Stat label="Findings" value={String(report.findings.length)} />
          <Stat label="Analysis time" value={report.resources.duration_ms != null ? `${(report.resources.duration_ms / 1000).toFixed(2)} s${data.cached ? " (cached)" : ""}` : "—"} />
          {!report.complete ? (
            <p className="col-span-2 flex items-start gap-1.5 text-amber-700 sm:col-span-4 dark:text-amber-400">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              Partial analysis: {report.incomplete.join("; ")}. Nothing is claimed for the skipped parts.
            </p>
          ) : null}
          {report.sampled ? <p className="text-muted-foreground col-span-2 sm:col-span-4">Sampling: {report.sampling}.</p> : null}
        </CardContent>
      </Card>

      <section className="mt-4 space-y-2" aria-label="Recommendations">
        <h3 className="flex items-center gap-1.5 text-sm font-medium">
          <Sparkles className="text-primary size-4" aria-hidden />
          Recommendations for {OBJECTIVES.find((o) => o.value === data.objective)?.label.toLowerCase()}
        </h3>
        {actionable.length === 0 ? (
          <p className="text-muted-foreground text-xs">No transformation is recommended for this objective.</p>
        ) : (
          actionable.map((r) => <RecommendationRow key={r.id} rec={r} />)
        )}
        {actionable.length ? (
          <p className="text-muted-foreground text-xs">
            To apply them, describe your objective in the{" "}
            <Link href="/pipelines" className="text-foreground underline underline-offset-2">
              Pipeline Builder
            </Link>
            ; each consequential change is asked as a decision first.
          </p>
        ) : null}
      </section>

      {unsupported.length ? (
        <section className="mt-4 space-y-1" aria-label="Unsupported recommendations">
          <h3 className="flex items-center gap-1.5 text-sm font-medium">
            <Ban className="text-muted-foreground size-4" aria-hidden />
            Not expressible as pipeline operations
          </h3>
          <ul className="text-muted-foreground list-disc space-y-0.5 pl-5 text-xs">
            {unsupported.map((r) => (
              <li key={r.id}>
                <span className="text-foreground">{r.title}</span> — {r.unsupported_reason}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="mt-4 space-y-2" aria-label="Findings">
        <h3 className="flex items-center gap-1.5 text-sm font-medium">
          <Lightbulb className="text-muted-foreground size-4" aria-hidden />
          Findings ({findings.length})
        </h3>
        {findings.length === 0 ? (
          <p className="text-muted-foreground text-xs">No issues or relationships were found in the analysed rows.</p>
        ) : (
          <ul className="divide-y rounded-md border">
            {findings.map((f) => (
              <li key={f.id} className="space-y-1 p-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <p className="text-sm">{f.title}</p>
                  <BasisBadge basis={f.basis} confidence={f.confidence} />
                </div>
                <p className="text-muted-foreground text-xs">{f.suggested_action}</p>
                <Disclosure label="Evidence and limitations">
                  <FindingDetails finding={f} />
                </Disclosure>
              </li>
            ))}
          </ul>
        )}
        {advisories.length ? (
          <p className="text-muted-foreground text-xs">
            {advisories.length} observation(s) are informational only: associations such as correlation never justify
            removing a column on their own.
          </p>
        ) : null}
      </section>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <span className="text-muted-foreground mb-0.5 block">{label}</span>
      <span className="font-medium tabular-nums">{value}</span>
    </div>
  );
}

function RecommendationRow({ rec }: { rec: Recommendation }) {
  return (
    <div className="space-y-1 rounded-md border p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="text-sm font-medium">{rec.title}</p>
        <div className="flex flex-wrap gap-1">
          <BasisBadge basis={rec.basis} confidence={rec.confidence} />
          {rec.requires_approval ? (
            <Badge variant="outline" className="text-[11px] font-normal">
              Needs approval
            </Badge>
          ) : null}
        </div>
      </div>
      <p className="text-xs">{rec.why}</p>
      <p className="text-muted-foreground text-xs">Action: {rec.action}</p>
      <Disclosure label="Why, evidence and alternatives">
        <RecommendationEvidence rec={rec} />
        {rec.options.length > 2 ? (
          <p>
            <span className="font-medium">Alternatives: </span>
            {rec.options
              .filter((o) => o.value !== "accept" && o.value !== "reject")
              .map((o) => o.label)
              .join("; ")}
          </p>
        ) : null}
      </Disclosure>
    </div>
  );
}
