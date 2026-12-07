"use client";

import { useState } from "react";
import { X } from "lucide-react";

import { CopyButton } from "@/components/common/feedback";
import type { DatasetPreviewResponse } from "@/lib/api/types";
import { formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

import { ColumnType } from "./column-type";

interface DatasetPreviewTableProps {
  preview: DatasetPreviewResponse;
  /** Inferred types by column, for header indicators (optional). */
  types?: Record<string, string>;
}

function text(v: unknown): string {
  return v === null || v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v);
}

export function DatasetPreviewTable({ preview, types }: DatasetPreviewTableProps) {
  const [inspect, setInspect] = useState<number | null>(null);
  if (preview.columns.length === 0 || preview.rows.length === 0) {
    return <div className="text-muted-foreground p-8 text-center text-sm">No preview rows available for this dataset.</div>;
  }
  const row = inspect != null ? preview.rows[inspect] : null;

  return (
    <div className="space-y-2">
      <div className="text-muted-foreground flex items-center justify-between px-1 text-xs">
        <span>
          First {preview.rows.length} of {formatNumber(preview.total_rows)} rows · select a row to inspect it
        </span>
        <span>{preview.columns.length} columns</span>
      </div>
      <div className={cn("grid gap-3", row && "lg:grid-cols-[minmax(0,1fr)_20rem]")}>
        <div className="bg-card max-h-[32rem] overflow-auto rounded-xl border">
          <table className="w-full border-separate border-spacing-0 text-left text-xs">
            <thead>
              <tr>
                <th className="bg-muted text-muted-foreground sticky top-0 left-0 z-20 w-12 border-r border-b px-3 py-2 text-center font-mono text-[10px] font-normal select-none">#</th>
                {preview.columns.map((col) => (
                  <th key={col} className="bg-muted sticky top-0 z-10 border-r border-b px-3 py-2 font-semibold whitespace-nowrap">
                    <span className="flex items-center gap-1.5">
                      {types ? <ColumnType type={types[col]} showLabel={false} /> : null}
                      {col}
                    </span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="font-mono">
              {preview.rows.map((r, idx) => (
                <tr
                  key={idx}
                  onClick={() => setInspect(inspect === idx ? null : idx)}
                  className={cn("group/row cursor-pointer transition-colors", inspect === idx ? "bg-primary/[0.07]" : "hover:bg-muted/40")}
                  aria-selected={inspect === idx}
                >
                  <td className={cn("bg-card text-muted-foreground group-hover/row:bg-muted sticky left-0 border-r border-b px-3 py-1.5 text-center text-[10px] select-none", inspect === idx && "bg-primary/10 text-primary font-semibold")}>
                    {idx + 1}
                  </td>
                  {preview.columns.map((col) => {
                    const val = r[col];
                    return (
                      <td key={col} className="max-w-72 truncate border-r border-b px-3 py-1.5 whitespace-nowrap" title={text(val)}>
                        {val === null || val === undefined || val === "" ? (
                          <span className="text-muted-foreground/60 font-sans text-[11px] italic">null</span>
                        ) : (
                          text(val)
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {row ? (
          <aside aria-label={`Row ${(inspect ?? 0) + 1}`} className="bg-card animate-fade-up max-h-[32rem] overflow-hidden rounded-xl border lg:flex lg:flex-col">
            <div className="flex items-center gap-2 border-b px-3 py-2.5">
              <p className="text-sm font-semibold">Row {(inspect ?? 0) + 1}</p>
              <CopyButton value={JSON.stringify(row, null, 2)} label="Copy row as JSON" className="ml-auto" />
              <button type="button" onClick={() => setInspect(null)} className="hover:bg-muted rounded p-1" aria-label="Close row inspector">
                <X className="size-3.5" aria-hidden />
              </button>
            </div>
            <dl className="divide-y overflow-y-auto">
              {preview.columns.map((col) => (
                <div key={col} className="px-3 py-1.5 text-xs">
                  <dt className="text-muted-foreground flex items-center gap-1.5 font-mono">
                    {types ? <ColumnType type={types[col]} showLabel={false} /> : null}
                    {col}
                  </dt>
                  <dd className="mt-0.5 font-mono break-all">
                    {row[col] === null || row[col] === undefined || row[col] === "" ? <span className="text-muted-foreground italic">null</span> : text(row[col])}
                  </dd>
                </div>
              ))}
            </dl>
          </aside>
        ) : null}
      </div>
    </div>
  );
}
