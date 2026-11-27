"use client";

import { useState } from "react";
import { ArrowRight, Database, FileSpreadsheet, Search } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { Dataset } from "@/lib/api/types";
import { formatBytes, formatDate, formatNumber } from "@/lib/formatters";

interface DatasetListProps {
  datasets: Dataset[];
  onSelectDataset: (dataset: Dataset) => void;
}

export function DatasetList({ datasets, onSelectDataset }: DatasetListProps) {
  const [search, setSearch] = useState("");

  const filtered = datasets.filter((d) => {
    const term = search.toLowerCase();
    return d.name.toLowerCase().includes(term) || d.original_filename.toLowerCase().includes(term);
  });

  if (datasets.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-border p-12 text-center bg-card">
        <div className="bg-muted text-muted-foreground flex size-12 items-center justify-center rounded-xl mb-3">
          <Database className="size-6" aria-hidden />
        </div>
        <h3 className="font-semibold text-base text-foreground">No datasets registered yet</h3>
        <p className="text-sm text-muted-foreground max-w-sm mt-1 mb-4">
          Upload a CSV file to inspect its inferred schema, validate data quality, and build
          pipeline specifications.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-4">
        <div className="relative flex-1 max-w-sm">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 size-4 text-muted-foreground pointer-events-none" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search datasets by name..."
            className="w-full rounded-md border border-input bg-background pl-9 pr-3 py-1.5 text-sm outline-none focus:border-ring focus:ring-1 focus:ring-ring"
          />
        </div>
        <span className="text-xs text-muted-foreground tabular-nums">
          Showing {filtered.length} of {datasets.length} datasets
        </span>
      </div>

      <div className="overflow-x-auto rounded-lg border border-border bg-card">
        <table className="w-full text-left text-xs border-collapse">
          <thead>
            <tr className="border-b border-border bg-muted/50 font-medium text-muted-foreground">
              <th className="py-2.5 px-3">Dataset Name</th>
              <th className="py-2.5 px-3">Records</th>
              <th className="py-2.5 px-3">Columns</th>
              <th className="py-2.5 px-3">Size</th>
              <th className="py-2.5 px-3">Uploaded</th>
              <th className="py-2.5 px-3">Status</th>
              <th className="py-2.5 px-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            {filtered.map((dataset) => (
              <tr key={dataset.id} className="hover:bg-muted/30 transition-colors group">
                <td className="py-2.5 px-3">
                  <div className="flex items-center gap-2">
                    <FileSpreadsheet className="size-4 text-primary shrink-0" aria-hidden />
                    <div>
                      <p className="font-medium text-foreground">{dataset.name}</p>
                      <p className="text-[11px] text-muted-foreground">
                        {dataset.original_filename}
                      </p>
                    </div>
                  </div>
                </td>
                <td className="py-2.5 px-3 font-mono tabular-nums">
                  {formatNumber(dataset.row_count)}
                </td>
                <td className="py-2.5 px-3 font-mono tabular-nums">
                  {formatNumber(dataset.column_count)}
                </td>
                <td className="py-2.5 px-3 font-mono tabular-nums">
                  {formatBytes(dataset.file_size_bytes)}
                </td>
                <td className="py-2.5 px-3 text-muted-foreground whitespace-nowrap">
                  {formatDate(dataset.created_at)}
                </td>
                <td className="py-2.5 px-3">
                  <Badge
                    variant="outline"
                    className="text-[10px] bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
                  >
                    Ready
                  </Badge>
                </td>
                <td className="py-2.5 px-3 text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => onSelectDataset(dataset)}
                    className="h-7 text-xs gap-1 group-hover:text-primary cursor-pointer"
                  >
                    <span>Inspect</span>
                    <ArrowRight className="size-3" aria-hidden />
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
