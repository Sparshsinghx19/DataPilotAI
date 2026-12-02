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
      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
      : basis === "statistical"
        ? "border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-400"
        : "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-400";
  return (
    <Badge variant="outline" className={cn("text-[11px] font-normal", tone)}>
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
        <p className="text-amber-700 dark:text-amber-400">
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
