"use client";

import { useMemo, useState } from "react";
import { ArrowDownUp } from "lucide-react";

import type { DatasetQualityResponse } from "@/lib/api/types";
import { formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

import { ColumnType } from "./column-type";

interface DatasetQualityViewProps {
  quality: DatasetQualityResponse;
  types?: Record<string, string>;
}

type SortKey = "order" | "nulls" | "distinct" | "coercion";

function Tile({ label, value, sub, tone }: { label: string; value: string; sub: string; tone?: "warning" | "good" }) {
  return (
    <div className="bg-card ring-foreground/[0.07] shadow-card rounded-xl p-4 ring-1">
      <p className="text-muted-foreground text-xs font-medium">{label}</p>
      <p className={cn("mt-1 text-2xl font-semibold tracking-tight tabular-nums", tone === "warning" && "text-warning", tone === "good" && "text-success")}>{value}</p>
      <p className="text-muted-foreground mt-0.5 text-xs">{sub}</p>
    </div>
  );
}

/** Profile measured at ingestion. Every figure comes from the quality endpoint; nothing is scored. */
export function DatasetQualityView({ quality, types }: DatasetQualityViewProps) {
  const [sort, setSort] = useState<SortKey>("order");
  const columns = Object.keys(quality.null_percentages);
  const dupPct = quality.row_count > 0 ? (quality.duplicate_row_count / quality.row_count) * 100 : 0;
  const withNulls = columns.filter((c) => (quality.null_percentages[c] ?? 0) > 0).length;
  const coercionTotal = Object.values(quality.coercion_errors).reduce((n, v) => n + v, 0);
  const coercionCols = Object.values(quality.coercion_errors).filter((v) => v > 0).length;

  const sorted = useMemo(() => {
    const list = [...columns];
    if (sort === "nulls") list.sort((a, b) => (quality.null_percentages[b] ?? 0) - (quality.null_percentages[a] ?? 0));
    if (sort === "distinct") list.sort((a, b) => (quality.distinct_counts[b] ?? 0) - (quality.distinct_counts[a] ?? 0));
    if (sort === "coercion") list.sort((a, b) => (quality.coercion_errors[b] ?? 0) - (quality.coercion_errors[a] ?? 0));
    return list;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- columns derives from quality
  }, [quality, sort]);

  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Tile label="Records profiled" value={formatNumber(quality.row_count)} sub={`${quality.column_count} columns`} />
        <Tile label="Duplicate rows" value={formatNumber(quality.duplicate_row_count)} sub={`${dupPct.toFixed(1)}% of records`} tone={quality.duplicate_row_count ? "warning" : undefined} />
        <Tile label="Columns with nulls" value={String(withNulls)} sub={`of ${columns.length} columns`} tone={withNulls ? "warning" : "good"} />
        <Tile label="Type coercion errors" value={formatNumber(coercionTotal)} sub={coercionCols ? `in ${coercionCols} column(s)` : "Every value matched its inferred type"} tone={coercionTotal ? "warning" : "good"} />
      </div>

      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Column profile</h3>
          <label className="text-muted-foreground flex items-center gap-1.5 text-xs">
            <ArrowDownUp className="size-3.5" aria-hidden />
            Sort
            <select value={sort} onChange={(e) => setSort(e.target.value as SortKey)} className="field-select field-select-sm w-auto">
              <option value="order">Column order</option>
              <option value="nulls">Most nulls</option>
              <option value="distinct">Most distinct</option>
              <option value="coercion">Most coercion errors</option>
            </select>
          </label>
        </div>
        <div className="bg-card max-h-[32rem] overflow-auto rounded-xl border">
          <table className="w-full border-separate border-spacing-0 text-left text-xs">
            <thead className="text-muted-foreground">
              <tr>
                {["Column", "Distinct", "Coercion errors", "Null %", "Completeness"].map((h) => (
                  <th key={h} className={cn("bg-muted sticky top-0 border-b px-3 py-2 font-medium", h === "Completeness" && "w-48")}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sorted.map((col) => {
                const nullPct = quality.null_percentages[col] ?? 0;
                const complete = Math.max(0, 100 - nullPct);
                const coercion = quality.coercion_errors[col] ?? 0;
                return (
                  <tr key={col} className="hover:bg-muted/40 transition-colors">
                    <td className="border-b px-3 py-2 font-mono font-medium">
                      <span className="flex items-center gap-1.5">
                        {types ? <ColumnType type={types[col]} showLabel={false} /> : null}
                        {col}
                      </span>
                    </td>
                    <td className="border-b px-3 py-2 font-mono tabular-nums">{formatNumber(quality.distinct_counts[col] ?? 0)}</td>
                    <td className={cn("border-b px-3 py-2 font-mono tabular-nums", coercion ? "text-warning font-medium" : "text-muted-foreground")}>{formatNumber(coercion)}</td>
                    <td className={cn("border-b px-3 py-2 font-mono tabular-nums", nullPct > 0 ? "text-warning font-medium" : "text-muted-foreground")}>{nullPct.toFixed(2)}%</td>
                    <td className="border-b px-3 py-2">
                      <div className="flex items-center gap-2">
                        <div className="bg-muted h-1.5 flex-1 overflow-hidden rounded-full">
                          <div
                            className={cn("animate-grow-x h-full origin-left rounded-full", complete >= 99 ? "bg-success" : complete >= 90 ? "bg-warning" : "bg-destructive")}
                            style={{ width: `${complete}%` }}
                          />
                        </div>
                        <span className="text-muted-foreground w-10 text-right text-[11px] tabular-nums">{complete.toFixed(0)}%</span>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
