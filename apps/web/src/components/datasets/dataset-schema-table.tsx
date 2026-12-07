"use client";

import { useState } from "react";
import { Search } from "lucide-react";

import type { DatasetSchemaColumn } from "@/lib/api/types";

import { ColumnType } from "./column-type";

interface DatasetSchemaTableProps {
  columns: DatasetSchemaColumn[];
}

export function DatasetSchemaTable({ columns }: DatasetSchemaTableProps) {
  const [query, setQuery] = useState("");
  if (columns.length === 0) {
    return <div className="text-muted-foreground p-8 text-center text-sm">No schema columns available.</div>;
  }
  const q = query.trim().toLowerCase();
  const shown = q ? columns.filter((c) => c.name.toLowerCase().includes(q) || c.inferred_type.toLowerCase().includes(q)) : columns;

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <label className="relative block w-full max-w-xs">
          <span className="sr-only">Filter columns</span>
          <Search className="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2" aria-hidden />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter columns or types"
            className="bg-background focus-visible:ring-ring/40 h-8 w-full rounded-md border pr-2 pl-8 text-[13px] outline-none focus-visible:ring-3"
          />
        </label>
        <span className="text-muted-foreground text-xs tabular-nums">
          {shown.length} of {columns.length} columns
        </span>
      </div>
      <div className="bg-card max-h-[32rem] overflow-auto rounded-xl border">
        <table className="w-full border-separate border-spacing-0 text-left text-xs">
          <thead className="text-muted-foreground">
            <tr>
              {["#", "Column", "Inferred type", "Nullable", "Sample values"].map((h) => (
                <th key={h} className="bg-muted sticky top-0 border-b px-3 py-2 font-medium">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((col) => (
              <tr key={col.name} className="hover:bg-muted/40 transition-colors">
                <td className="text-muted-foreground border-b px-3 py-2 tabular-nums">{columns.indexOf(col) + 1}</td>
                <td className="border-b px-3 py-2 font-mono font-medium">{col.name}</td>
                <td className="border-b px-3 py-2">
                  <ColumnType type={col.inferred_type} />
                </td>
                <td className="border-b px-3 py-2">
                  {col.nullable ? <span className="text-warning font-medium">Yes</span> : <span className="text-muted-foreground">No</span>}
                </td>
                <td className="text-muted-foreground border-b px-3 py-2 font-mono text-[11px]">
                  {col.sample_values && col.sample_values.length > 0 ? (
                    <div className="flex flex-wrap gap-1">
                      {col.sample_values.map((val, i) => (
                        <span key={i} className="bg-muted text-foreground max-w-48 truncate rounded px-1.5 py-0.5">
                          {String(val)}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <span className="text-muted-foreground/60 font-sans italic">None</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
