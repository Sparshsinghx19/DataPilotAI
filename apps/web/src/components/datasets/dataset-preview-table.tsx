import type { DatasetPreviewResponse } from "@/lib/api/types";
import { formatNumber } from "@/lib/formatters";

interface DatasetPreviewTableProps {
  preview: DatasetPreviewResponse;
}

export function DatasetPreviewTable({ preview }: DatasetPreviewTableProps) {
  if (preview.columns.length === 0 || preview.rows.length === 0) {
    return (
      <div className="p-8 text-center text-sm text-muted-foreground">
        No preview rows available for this dataset.
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-xs text-muted-foreground px-1">
        <span>
          Showing first {preview.rows.length} of {formatNumber(preview.total_rows)} rows
        </span>
        <span>{preview.columns.length} columns</span>
      </div>
      <div className="overflow-x-auto rounded-lg border border-border bg-card">
        <table className="w-full text-left text-xs border-collapse">
          <thead>
            <tr className="border-b border-border bg-muted/50 font-medium text-muted-foreground">
              <th className="py-2 px-3 border-r border-border/50 w-12 text-center select-none font-mono text-[10px]">
                #
              </th>
              {preview.columns.map((col) => (
                <th
                  key={col}
                  className="py-2 px-3 border-r border-border/50 font-semibold text-foreground whitespace-nowrap"
                >
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60 font-mono">
            {preview.rows.map((row, idx) => (
              <tr key={idx} className="hover:bg-muted/30 transition-colors">
                <td className="py-1.5 px-3 border-r border-border/50 text-center text-muted-foreground select-none text-[10px]">
                  {idx + 1}
                </td>
                {preview.columns.map((col) => {
                  const val = row[col];
                  return (
                    <td key={col} className="py-1.5 px-3 border-r border-border/50 whitespace-nowrap">
                      {val === null || val === undefined ? (
                        <span className="text-muted-foreground/50 italic font-sans text-[11px]">
                          null
                        </span>
                      ) : (
                        <span className="text-foreground">{String(val)}</span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
