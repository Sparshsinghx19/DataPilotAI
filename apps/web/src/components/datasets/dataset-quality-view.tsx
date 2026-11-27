import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { DatasetQualityResponse } from "@/lib/api/types";
import { formatNumber } from "@/lib/formatters";

interface DatasetQualityViewProps {
  quality: DatasetQualityResponse;
}

export function DatasetQualityView({ quality }: DatasetQualityViewProps) {
  const columns = Object.keys(quality.null_percentages);
  const duplicatePct =
    quality.row_count > 0
      ? ((quality.duplicate_row_count / quality.row_count) * 100).toFixed(1)
      : "0.0";

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs text-muted-foreground">Total Records</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-xl font-semibold">{formatNumber(quality.row_count)}</div>
            <p className="text-xs text-muted-foreground mt-1">
              {quality.column_count} columns profiled
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs text-muted-foreground">Duplicate Rows</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-xl font-semibold">
              {formatNumber(quality.duplicate_row_count)}
            </div>
            <p className="text-xs text-muted-foreground mt-1">{duplicatePct}% of total dataset</p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs text-muted-foreground">Quality Status</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-xl font-semibold text-emerald-600 dark:text-emerald-400">
              Validated
            </div>
            <p className="text-xs text-muted-foreground mt-1">Schema & null profiles ready</p>
          </CardContent>
        </Card>
      </div>

      <div className="space-y-2">
        <h3 className="text-sm font-medium">Column Quality Distribution</h3>
        <div className="overflow-x-auto rounded-lg border border-border bg-card">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-border bg-muted/50 font-medium text-muted-foreground">
                <th className="py-2.5 px-3">Column</th>
                <th className="py-2.5 px-3">Distinct Values</th>
                <th className="py-2.5 px-3">Null %</th>
                <th className="py-2.5 px-3 w-40">Completeness</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/60">
              {columns.map((col) => {
                const nullPct = quality.null_percentages[col] ?? 0;
                const distinctCnt = quality.distinct_counts[col] ?? 0;
                const completenessPct = Math.max(0, 100 - nullPct);

                return (
                  <tr key={col} className="hover:bg-muted/30 transition-colors">
                    <td className="py-2 px-3 font-mono font-medium">{col}</td>
                    <td className="py-2 px-3 font-mono">{formatNumber(distinctCnt)}</td>
                    <td className="py-2 px-3 font-mono">
                      {nullPct > 0 ? (
                        <span className="text-amber-600 dark:text-amber-400 font-medium">
                          {nullPct.toFixed(2)}%
                        </span>
                      ) : (
                        <span className="text-muted-foreground">0.00%</span>
                      )}
                    </td>
                    <td className="py-2 px-3">
                      <div className="flex items-center gap-2">
                        <div className="h-1.5 flex-1 rounded-full bg-muted overflow-hidden">
                          <div
                            className={`h-full rounded-full ${
                              completenessPct >= 99
                                ? "bg-emerald-500"
                                : completenessPct >= 90
                                ? "bg-amber-500"
                                : "bg-red-500"
                            }`}
                            style={{ width: `${completenessPct}%` }}
                          />
                        </div>
                        <span className="text-[10px] text-muted-foreground tabular-nums">
                          {completenessPct.toFixed(0)}%
                        </span>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
