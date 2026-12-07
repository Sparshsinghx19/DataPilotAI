"use client";

import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { BASIS_LABELS, type DataFinding, type EvidenceBasis, type Level, type Recommendation } from "@/lib/api/intelligence";
import { cn } from "@/lib/utils";

/** Evidence basis, not a fake percentage: says what was actually checked. */
export function BasisBadge({ basis, confidence }: { basis: EvidenceBasis; confidence?: Level }) {
  const tone =
    basis === "record_verified"
      ? "border-success/30 bg-success/10 text-success"
      : basis === "statistical"
        ? "border-primary/30 bg-primary/10 text-primary"
        : "border-warning/30 bg-warning/10 text-warning-ink";
  return (
    <Badge variant="outline" className={cn("text-xs font-normal", tone)}>
      {BASIS_LABELS[basis]}
      {confidence ? <span className="opacity-75"> · {confidence} confidence</span> : null}
    </Badge>
  );
}

export function Disclosure({ label, children }: { label: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-xs font-medium"
      >
        {open ? <ChevronDown className="size-3.5" aria-hidden /> : <ChevronRight className="size-3.5" aria-hidden />}
        {label}
      </button>
      {open ? <div className="mt-1.5 space-y-1.5 pl-4 text-xs">{children}</div> : null}
    </div>
  );
}

export function coverageText(f: Pick<DataFinding, "coverage">): string {
  const c = f.coverage;
  if (c.method === "metadata") return "From declared metadata; no records inspected.";
  if (c.method === "names_only") return "From column names only; no records inspected.";
  const total = c.rows_total ?? c.rows_analyzed;
  return c.sampled
    ? `Checked on ${c.rows_analyzed.toLocaleString()} of ${total.toLocaleString()} rows (sample).`
    : `Checked on all ${c.rows_analyzed.toLocaleString()} rows.`;
}

export function FindingDetails({ finding }: { finding: DataFinding }) {
  return (
    <>
      {finding.evidence.length ? (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
          {finding.evidence.map((e) => (
            <div key={e.label} className="contents">
              <dt className="text-muted-foreground">{e.label}</dt>
              <dd className="font-mono">{String(e.value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      <p className="text-muted-foreground">{coverageText(finding)}</p>
      {finding.limitations.length ? (
        <ul className="text-muted-foreground list-disc pl-4">
          {finding.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

export function RecommendationEvidence({ rec }: { rec: Recommendation }) {
  const removed = rec.schema_change.removed ?? [];
  const types = Object.entries(rec.schema_change.type_changes ?? {});
  return (
    <>
      {rec.evidence.length ? (
        <ul className="font-mono">
          {rec.evidence.map((e) => (
            <li key={e}>{e}</li>
          ))}
        </ul>
      ) : (
        <p className="text-muted-foreground">No record-level evidence: {BASIS_LABELS[rec.basis].toLowerCase()}.</p>
      )}
      {removed.length || types.length ? (
        <p>
          <span className="font-medium">Schema change: </span>
          {removed.length ? `removes ${removed.join(", ")}` : null}
          {removed.length && types.length ? "; " : null}
          {types.map(([c, t]) => `${c}: ${t}`).join(", ")}
        </p>
      ) : null}
      <p>
        <span className="font-medium">Impact: </span>
        {rec.impact}
      </p>
      {rec.information_loss ? (
        <p className="text-warning-ink">
          <span className="font-medium">Possible information loss: </span>
          {rec.information_loss}
        </p>
      ) : null}
      {rec.limitations.length ? (
        <ul className="text-muted-foreground list-disc pl-4">
          {rec.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

const SEVERITY_STYLE: Record<DataFinding["severity"], { bar: string; label: string; text: string }> = {
  high: { bar: "bg-destructive", label: "High", text: "text-destructive" },
  medium: { bar: "bg-warning", label: "Medium", text: "text-warning-ink" },
  low: { bar: "bg-primary", label: "Low", text: "text-primary" },
  info: { bar: "bg-muted-foreground/40", label: "Info", text: "text-muted-foreground" },
};

/** Three-step meter for the backend's own confidence level; no number is invented. */
export function ConfidenceMeter({ level }: { level: Level }) {
  const filled = level === "high" ? 3 : level === "medium" ? 2 : 1;
  return (
    <span className="inline-flex items-center gap-1.5 text-xs" title={`${level} confidence (reported by the analysis)`}>
      <span className="flex gap-0.5" aria-hidden>
        {[1, 2, 3].map((i) => (
          <span key={i} className={cn("h-2.5 w-1.5 rounded-sm", i <= filled ? "bg-primary" : "bg-muted")} />
        ))}
      </span>
      <span className="text-muted-foreground capitalize">{level} confidence</span>
    </span>
  );
}

/** Rows actually inspected, as a bar; metadata and name-only findings say that no rows were read. */
export function CoverageBar({ coverage }: { coverage: DataFinding["coverage"] }) {
  if (coverage.method === "metadata" || coverage.method === "names_only") {
    return <p className="text-muted-foreground text-xs">{coverageText({ coverage })}</p>;
  }
  const total = coverage.rows_total ?? coverage.rows_analyzed;
  const share = total > 0 ? Math.min(1, coverage.rows_analyzed / total) : 0;
  return (
    <div>
      <div className="text-muted-foreground flex justify-between text-[11px] tabular-nums">
        <span>Rows inspected</span>
        <span>
          {coverage.rows_analyzed.toLocaleString()} / {total.toLocaleString()}
        </span>
      </div>
      <div className="bg-muted mt-1 h-1.5 overflow-hidden rounded-full">
        <div className={cn("animate-grow-x h-full origin-left rounded-full", coverage.sampled ? "bg-signal" : "bg-success")} style={{ width: `${share * 100}%` }} />
      </div>
    </div>
  );
}

export function FindingCard({ finding }: { finding: DataFinding }) {
  const s = SEVERITY_STYLE[finding.severity];
  const numeric = finding.evidence.filter((e) => typeof e.value === "number");
  const other = finding.evidence.filter((e) => typeof e.value !== "number");
  return (
    <li className="panel relative overflow-hidden p-4 pl-5">
      <span className={cn("absolute inset-y-0 left-0 w-1", s.bar)} aria-hidden />
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className={cn("text-[11px] font-semibold tracking-wide uppercase", s.text)}>
            {s.label} · {finding.kind.replaceAll("_", " ")}
          </p>
          <p className="mt-0.5 text-sm font-medium">{finding.title}</p>
        </div>
        <BasisBadge basis={finding.basis} />
      </div>
      {finding.columns.length ? (
        <ul className="mt-2 flex flex-wrap gap-1" aria-label="Columns">
          {finding.columns.map((c) => (
            <li key={c} className="bg-muted rounded px-1.5 py-0.5 font-mono text-[11px]">
              {c}
            </li>
          ))}
        </ul>
      ) : null}
      {numeric.length ? (
        <dl className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
          {numeric.slice(0, 3).map((e) => (
            <div key={e.label} className="bg-muted/40 rounded-lg border px-2.5 py-1.5">
              <dt className="text-muted-foreground truncate text-[11px]">{e.label}</dt>
              <dd className="text-sm font-semibold tabular-nums">{(e.value as number).toLocaleString()}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      <div className="mt-3 grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
        <CoverageBar coverage={finding.coverage} />
        <ConfidenceMeter level={finding.confidence} />
      </div>
      <p className="text-foreground/80 mt-3 text-[13px]">{finding.suggested_action}</p>
      {other.length || numeric.length > 3 || finding.limitations.length ? (
        <div className="mt-2">
          <Disclosure label="Evidence and limitations">
            {[...numeric.slice(3), ...other].length ? (
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
                {[...numeric.slice(3), ...other].map((e) => (
                  <div key={e.label} className="contents">
                    <dt className="text-muted-foreground">{e.label}</dt>
                    <dd className="font-mono">{String(e.value)}</dd>
                  </div>
                ))}
              </dl>
            ) : null}
            <p className="text-muted-foreground">{coverageText(finding)}</p>
            {finding.limitations.length ? (
              <ul className="text-muted-foreground list-disc pl-4">
                {finding.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            ) : null}
          </Disclosure>
        </div>
      ) : (
        <p className="text-muted-foreground mt-2 text-xs">{coverageText(finding)}</p>
      )}
    </li>
  );
}
