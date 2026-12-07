"use client";

import { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, ChevronRight, Database, FileSpreadsheet, Search, Workflow, X } from "lucide-react";

import { relative } from "@/components/operations/format";
import type { Dataset } from "@/lib/api/types";
import { formatBytes, formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

interface DatasetListProps {
  datasets: Dataset[];
  onSelectDataset: (dataset: Dataset) => void;
}

type SortKey = "name" | "rows" | "columns" | "size" | "created";
type Origin = "all" | "upload" | "output";

const COLUMNS: { key: SortKey; label: string; numeric?: boolean; className?: string }[] = [
  { key: "name", label: "Dataset" },
  { key: "rows", label: "Records", numeric: true },
  { key: "columns", label: "Columns", numeric: true, className: "hidden md:table-cell" },
  { key: "size", label: "Size", numeric: true, className: "hidden md:table-cell" },
  { key: "created", label: "Added" },
];

function value(d: Dataset, key: SortKey): number | string {
  switch (key) {
    case "name":
      return d.name.toLowerCase();
    case "rows":
      return d.row_count ?? -1;
    case "columns":
      return d.column_count ?? -1;
    case "size":
      return d.file_size_bytes;
    case "created":
      return d.created_at;
  }
}

export function DatasetList({ datasets, onSelectDataset }: DatasetListProps) {
  const [search, setSearch] = useState("");
  const [origin, setOrigin] = useState<Origin>("all");
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: "created", desc: true });

  const shown = useMemo(() => {
    const term = search.trim().toLowerCase();
    const list = datasets.filter(
      (d) =>
        (!term || d.name.toLowerCase().includes(term) || d.original_filename.toLowerCase().includes(term)) &&
        (origin === "all" || (origin === "output" ? Boolean(d.source_execution_id) : !d.source_execution_id)),
    );
    list.sort((a, b) => {
      const x = value(a, sort.key);
      const y = value(b, sort.key);
      const c = x < y ? -1 : x > y ? 1 : 0;
      return sort.desc ? -c : c;
    });
    return list;
  }, [datasets, search, origin, sort]);

  const outputs = datasets.filter((d) => d.source_execution_id).length;

  if (datasets.length === 0) {
    return (
      <div className="bg-canvas flex flex-col items-center justify-center rounded-xl border border-dashed p-12 text-center">
        <div className="bg-card text-primary shadow-card mb-3 flex size-12 items-center justify-center rounded-xl border">
          <Database className="size-6" aria-hidden />
        </div>
        <h3 className="text-base font-semibold">No datasets registered yet</h3>
        <p className="text-muted-foreground mt-1 max-w-sm text-sm">
          Upload a CSV file to inspect its inferred schema, profile its quality, and plan pipelines from it.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <label className="relative max-w-sm min-w-48 flex-1">
          <span className="sr-only">Search datasets</span>
          <Search className="text-muted-foreground pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2" aria-hidden />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by name or file"
            className="bg-background shadow-control focus-visible:border-ring focus-visible:ring-ring/40 h-9 w-full rounded-lg border pr-8 pl-9 text-sm outline-none focus-visible:ring-3"
          />
          {search ? (
            <button type="button" onClick={() => setSearch("")} className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2 rounded p-0.5" aria-label="Clear search">
              <X className="size-3.5" aria-hidden />
            </button>
          ) : null}
        </label>
        <div className="bg-muted flex gap-0.5 rounded-lg p-0.5" role="radiogroup" aria-label="Filter by origin">
          {(
            [
              ["all", `All ${datasets.length}`],
              ["upload", `Uploaded ${datasets.length - outputs}`],
              ["output", `Pipeline outputs ${outputs}`],
            ] as [Origin, string][]
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              role="radio"
              aria-checked={origin === k}
              onClick={() => setOrigin(k)}
              className={cn("rounded-md px-2.5 py-1 text-xs font-medium transition-colors", origin === k ? "bg-background shadow-card text-foreground" : "text-muted-foreground hover:text-foreground")}
            >
              {label}
            </button>
          ))}
        </div>
        <span className="text-muted-foreground ml-auto text-xs tabular-nums">
          {shown.length} of {datasets.length}
        </span>
      </div>

      <div className="bg-card ring-foreground/[0.07] shadow-card max-h-[calc(100svh-16rem)] min-h-48 overflow-auto rounded-xl ring-1">
        <table className="w-full border-separate border-spacing-0 text-left text-[13px]">
          <thead>
            <tr>
              {COLUMNS.map((c) => {
                const active = sort.key === c.key;
                return (
                  <th
                    key={c.key}
                    aria-sort={active ? (sort.desc ? "descending" : "ascending") : "none"}
                    className={cn("bg-muted/95 text-muted-foreground sticky top-0 z-10 border-b px-4 py-2.5 text-xs font-medium backdrop-blur", c.numeric && "text-right", c.className)}
                  >
                    <button
                      type="button"
                      onClick={() => setSort({ key: c.key, desc: active ? !sort.desc : c.key !== "name" })}
                      className={cn("hover:text-foreground inline-flex items-center gap-1 transition-colors", active && "text-foreground")}
                    >
                      {c.label}
                      {active ? sort.desc ? <ArrowDown className="size-3" aria-hidden /> : <ArrowUp className="size-3" aria-hidden /> : null}
                    </button>
                  </th>
                );
              })}
              <th className="bg-muted/95 sticky top-0 z-10 w-10 border-b backdrop-blur" aria-label="Open" />
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 ? (
              <tr>
                <td colSpan={6} className="text-muted-foreground px-4 py-10 text-center text-sm">
                  No datasets match.
                </td>
              </tr>
            ) : (
              shown.map((d) => (
                <tr
                  key={d.id}
                  tabIndex={0}
                  onClick={() => onSelectDataset(d)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") onSelectDataset(d);
                  }}
                  className="group/row hover:bg-muted/40 focus-visible:bg-primary/[0.05] cursor-pointer transition-colors outline-none"
                >
                  <td className="border-b px-4 py-2.5">
                    <div className="flex items-center gap-3">
                      <span className={cn("flex size-8 shrink-0 items-center justify-center rounded-lg", d.source_execution_id ? "bg-signal/12 text-signal" : "bg-primary/10 text-primary")}>
                        {d.source_execution_id ? <Workflow className="size-4" aria-hidden /> : <FileSpreadsheet className="size-4" aria-hidden />}
                      </span>
                      <div className="min-w-0">
                        <p className="group-hover/row:text-primary truncate font-mono font-medium transition-colors">{d.name}</p>
                        <p className="text-muted-foreground truncate text-xs">
                          {d.source_execution_id ? `Pipeline output · run ${d.source_execution_id.slice(0, 8)}` : d.original_filename}
                        </p>
                      </div>
                    </div>
                  </td>
                  <td className="border-b px-4 py-2.5 text-right font-mono tabular-nums">{formatNumber(d.row_count)}</td>
                  <td className="hidden border-b px-4 py-2.5 text-right font-mono tabular-nums md:table-cell">{formatNumber(d.column_count)}</td>
                  <td className="text-muted-foreground hidden border-b px-4 py-2.5 text-right font-mono tabular-nums md:table-cell">{formatBytes(d.file_size_bytes)}</td>
                  <td className="text-muted-foreground border-b px-4 py-2.5 whitespace-nowrap" title={new Date(d.created_at).toLocaleString()}>
                    {relative(d.created_at)}
                  </td>
                  <td className="border-b pr-3 text-right">
                    <ChevronRight className="text-muted-foreground/50 group-hover/row:text-primary inline size-4 transition-[color,transform] group-hover/row:translate-x-0.5" aria-hidden />
                    <span className="sr-only">Inspect {d.name}</span>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
