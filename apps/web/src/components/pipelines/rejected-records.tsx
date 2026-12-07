"use client";

import { Fragment, useEffect, useState } from "react";
import { Braces, ChevronRight, Loader2, Rows3 } from "lucide-react";

import { CopyButton } from "@/components/common/feedback";
import { ValidationErrors } from "@/components/pipelines/source-inputs";
import { Button } from "@/components/ui/button";
import { getRejected, type RejectedPage, type RejectedRecord } from "@/lib/api/executions";
import { cn } from "@/lib/utils";

const PAGE = 25;

function cellText(v: unknown): string {
  if (v === null || v === undefined) return "";
  return typeof v === "string" ? v : JSON.stringify(v);
}

/** The value in the failing column, or null when the reason applies to the whole row. */
export function failingValue(r: RejectedRecord): { present: boolean; text: string } {
  if (!r.column || !(r.column in r.record)) return { present: false, text: "" };
  const v = r.record[r.column];
  return { present: true, text: v === null || v === undefined || v === "" ? "(empty)" : cellText(v) };
}

function RecordDetail({ r }: { r: RejectedRecord }) {
  const [raw, setRaw] = useState(false);
  const json = JSON.stringify(r.record, null, 2);
  const entries = Object.entries(r.record);
  return (
    <div className="bg-muted/30 space-y-3 border-t px-4 py-3">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-muted-foreground">
          Source row <strong className="text-foreground tabular-nums">{r.input_row}</strong> · step <code className="text-foreground">{r.step_id}</code> · {r.category.replaceAll("_", " ")}
        </span>
        <span className="ml-auto flex items-center gap-1">
          <div className="bg-muted inline-flex rounded-md p-0.5" role="radiogroup" aria-label="Record view">
            <button type="button" role="radio" aria-checked={!raw} onClick={() => setRaw(false)} className={cn("flex items-center gap-1 rounded px-2 py-0.5 font-medium", !raw ? "bg-background shadow-card" : "text-muted-foreground")}>
              <Rows3 className="size-3" aria-hidden /> Fields
            </button>
            <button type="button" role="radio" aria-checked={raw} onClick={() => setRaw(true)} className={cn("flex items-center gap-1 rounded px-2 py-0.5 font-medium", raw ? "bg-background shadow-card" : "text-muted-foreground")}>
              <Braces className="size-3" aria-hidden /> JSON
            </button>
          </div>
          <CopyButton value={json} label="Copy record as JSON" />
        </span>
      </div>
      {raw ? (
        <pre className="bg-background max-h-72 overflow-auto rounded-lg border p-3 font-mono text-xs leading-relaxed">{json}</pre>
      ) : (
        <dl className="bg-background grid max-h-72 overflow-auto rounded-lg border sm:grid-cols-2">
          {entries.map(([k, v]) => {
            const failing = k === r.column;
            return (
              <div
                key={k}
                className={cn(
                  "group/kv flex min-w-0 items-baseline gap-3 border-b px-3 py-1.5 text-xs",
                  failing && "bg-destructive/[0.07] ring-destructive/30 ring-1 ring-inset",
                )}
              >
                <dt className={cn("w-32 shrink-0 truncate font-mono", failing ? "text-destructive font-semibold" : "text-muted-foreground")} title={k}>
                  {k}
                </dt>
                <dd className={cn("min-w-0 flex-1 font-mono break-all", failing && "text-destructive font-medium")}>
                  {v === null || v === undefined || v === "" ? <span className="text-muted-foreground italic">empty</span> : cellText(v)}
                </dd>
                <CopyButton value={cellText(v)} label={`Copy ${k}`} iconOnly className="opacity-0 group-hover/kv:opacity-100 focus-visible:opacity-100" />
              </div>
            );
          })}
        </dl>
      )}
    </div>
  );
}

/**
 * Rejected records of one run: compact rows with the reason and the failing value highlighted,
 * expandable to every field of the original record (or raw JSON). Values come from the run's
 * rejected-records file through the API; nothing here is derived or sampled.
 */
export function RejectedRecords({ executionId }: { executionId: string }) {
  const [reason, setReason] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<RejectedPage | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    getRejected(executionId, { offset, limit: PAGE, reason }, controller.signal)
      .then((p) => {
        setPage(p);
        setOpen(null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      });
    return () => controller.abort();
  }, [executionId, offset, reason]);

  if (error) return <ValidationErrors error={error} fallback="Rejected records could not be loaded." />;
  if (!page) return <Loader2 className="size-4 animate-spin" aria-label="Loading rejected records" />;
  if (!page.total && !reason) return <p className="text-muted-foreground text-xs">No records were rejected.</p>;

  const totalAll = page.reasons.reduce((n, r) => n + r.count, 0);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Filter by reason">
        <button
          type="button"
          role="radio"
          aria-checked={reason === null}
          onClick={() => { setReason(null); setOffset(0); }}
          className={cn("rounded-full border px-2.5 py-1 text-xs font-medium transition-colors", reason === null ? "bg-foreground text-background border-foreground" : "hover:bg-muted")}
        >
          All reasons <span className="tabular-nums opacity-70">{totalAll.toLocaleString()}</span>
        </button>
        {page.reasons.map((r) => (
          <button
            key={`${r.step_id}-${r.reason}`}
            type="button"
            role="radio"
            aria-checked={reason === r.reason}
            onClick={() => { setReason(r.reason); setOffset(0); }}
            className={cn("max-w-full truncate rounded-full border px-2.5 py-1 text-xs font-medium transition-colors", reason === r.reason ? "bg-foreground text-background border-foreground" : "hover:bg-muted")}
            title={`${r.step_id}: ${r.reason}`}
          >
            {r.reason} <span className="tabular-nums opacity-70">{r.count.toLocaleString()}</span>
          </button>
        ))}
      </div>

      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-left text-xs">
          <thead className="bg-muted/60 text-muted-foreground sticky top-0">
            <tr>
              <th className="w-8 px-2 py-2" aria-label="Expand" />
              <th className="px-2 py-2 font-medium">Source row</th>
              <th className="px-2 py-2 font-medium">Step</th>
              <th className="px-2 py-2 font-medium">Column</th>
              <th className="px-2 py-2 font-medium">Failing value</th>
              <th className="px-2 py-2 font-medium">Reason</th>
            </tr>
          </thead>
          <tbody>
            {page.items.map((r) => {
              const key = `${r.input_row}-${r.step_id}-${r.column ?? ""}`;
              const expanded = open === key;
              const value = failingValue(r);
              return (
                <Fragment key={key}>
                  <tr
                    className={cn("hover:bg-muted/40 cursor-pointer border-t align-middle transition-colors", expanded && "bg-muted/40")}
                    onClick={() => setOpen(expanded ? null : key)}
                  >
                    <td className="px-2 py-1.5">
                      <button
                        type="button"
                        aria-expanded={expanded}
                        aria-label={`${expanded ? "Hide" : "Show"} record from source row ${r.input_row}`}
                        onClick={(e) => { e.stopPropagation(); setOpen(expanded ? null : key); }}
                        className="hover:bg-muted rounded p-0.5"
                      >
                        <ChevronRight className={cn("size-3.5 transition-transform", expanded && "rotate-90")} aria-hidden />
                      </button>
                    </td>
                    <td className="px-2 py-1.5 tabular-nums">{r.input_row}</td>
                    <td className="px-2 py-1.5 font-mono">{r.step_id}</td>
                    <td className="px-2 py-1.5 font-mono">{r.column ?? "—"}</td>
                    <td className="max-w-48 px-2 py-1.5">
                      {value.present ? (
                        <span className="bg-destructive/[0.08] text-destructive ring-destructive/20 inline-block max-w-full truncate rounded px-1.5 py-0.5 font-mono ring-1" title={value.text}>
                          {value.text}
                        </span>
                      ) : (
                        <span className="text-muted-foreground">whole row</span>
                      )}
                    </td>
                    <td className="px-2 py-1.5">{r.reason}</td>
                  </tr>
                  {expanded ? (
                    <tr>
                      <td colSpan={6} className="p-0">
                        <RecordDetail r={r} />
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="text-muted-foreground tabular-nums">
          {page.total === 0 ? "0" : `${offset + 1}–${offset + page.items.length}`} of {page.total.toLocaleString()}
        </span>
        <span className="flex gap-1">
          <Button type="button" size="sm" variant="outline" className="h-7 text-xs" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
            Previous
          </Button>
          <Button type="button" size="sm" variant="outline" className="h-7 text-xs" disabled={offset + page.items.length >= page.total} onClick={() => setOffset(offset + PAGE)}>
            Next
          </Button>
        </span>
      </div>
    </div>
  );
}
