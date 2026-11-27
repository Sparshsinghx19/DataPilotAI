"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { formatBytes, formatDate, formatNumber } from "@/lib/formatters";
import { getWorkspaceUsage, type Meter, type WorkspaceUsage } from "@/lib/api/usage";
import { cn } from "@/lib/utils";

const BUCKET_LABELS: Record<string, string> = {
  api: "API requests",
  upload: "Uploads",
  ai: "AI questions",
  reindex: "Re-indexing",
};

function percent(meter: Meter): number {
  if (meter.limit <= 0) return 100;
  return Math.min(100, Math.round((meter.used / meter.limit) * 100));
}

function windowLabel(seconds: number): string {
  if (seconds % 3600 === 0) return seconds === 3600 ? "hour" : `${seconds / 3600} hours`;
  if (seconds % 60 === 0) return seconds === 60 ? "minute" : `${seconds / 60} minutes`;
  return `${seconds} seconds`;
}

function UsageBar({
  label,
  meter,
  format = formatNumber,
  hint,
}: {
  label: string;
  meter: Meter;
  format?: (value: number) => string;
  hint?: string;
}) {
  const pct = percent(meter);
  const tone = pct >= 100 ? "bg-destructive" : pct >= 80 ? "bg-amber-500" : "bg-primary";
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="font-medium">{label}</span>
        <span className="text-muted-foreground tabular-nums">
          {format(meter.used)} / {format(meter.limit)}
        </span>
      </div>
      <div
        className="bg-muted h-2 overflow-hidden rounded-full"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={meter.limit}
        aria-valuenow={meter.used}
      >
        <div className={cn("h-full rounded-full transition-all", tone)} style={{ width: `${pct}%` }} />
      </div>
      {hint ? <p className="text-muted-foreground text-xs">{hint}</p> : null}
    </div>
  );
}

/** Real, server-measured usage of the active workspace. No billing or plans. */
export function WorkspaceUsageSection() {
  const { activeWorkspace } = useAuth();
  const [usage, setUsage] = useState<WorkspaceUsage | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => {
    setLoading(true);
    setRefreshKey((k) => k + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    getWorkspaceUsage(controller.signal)
      .then((data) => {
        setUsage(data);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refreshKey]);

  return (
    <Card id="usage" className="scroll-mt-6 lg:col-span-2">
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div className="space-y-1.5">
          <CardTitle>Workspace usage</CardTitle>
          <CardDescription>
            {activeWorkspace ? `${activeWorkspace.name}. ` : null}
            Limits apply to the whole workspace and are enforced by the server.
          </CardDescription>
        </div>
        <Button variant="outline" size="sm" onClick={refresh} disabled={loading} className="shrink-0">
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} aria-hidden />
          Refresh
        </Button>
      </CardHeader>
      <CardContent>
        {error ? (
          <ErrorNotice error={error} fallback="Usage could not be loaded." onRetry={refresh} />
        ) : !usage ? (
          <p className="text-muted-foreground text-sm">Loading usage…</p>
        ) : (
          <div className="grid gap-8 md:grid-cols-2">
            <section aria-labelledby="usage-storage" className="space-y-4">
              <h3 id="usage-storage" className="text-muted-foreground text-xs font-medium tracking-wide uppercase">
                Storage and content
              </h3>
              <UsageBar
                label="Storage"
                meter={usage.storage_bytes}
                format={formatBytes}
                hint={`Available: ${formatBytes(Math.max(0, usage.storage_bytes.limit - usage.storage_bytes.used))}`}
              />
              <UsageBar label="Datasets" meter={usage.datasets} />
              <UsageBar label="Documents" meter={usage.documents} />
              <UsageBar label="Indexed chunks" meter={usage.indexed_chunks} />
              <p className="text-muted-foreground text-xs">
                Largest upload: {formatBytes(usage.max_dataset_upload_bytes)} per CSV,{" "}
                {formatBytes(usage.max_document_upload_bytes)} per document. Up to{" "}
                {usage.ingestion_in_progress.limit} documents can be processed at once (
                {usage.ingestion_in_progress.used} in progress).
              </p>
            </section>

            <section aria-labelledby="usage-ai" className="space-y-4">
              <h3 id="usage-ai" className="text-muted-foreground text-xs font-medium tracking-wide uppercase">
                AI usage
              </h3>
              <UsageBar
                label="AI requests today"
                meter={usage.ai.requests_today}
                hint={`Resets ${formatDate(usage.ai.day_resets_at)}`}
              />
              <UsageBar
                label="AI tokens this month"
                meter={usage.ai.tokens_this_month}
                hint={`Resets ${formatDate(usage.ai.month_resets_at)}`}
              />
              <dl className="grid grid-cols-2 gap-3 text-sm">
                <div>
                  <dt className="text-muted-foreground text-xs">Requests this month</dt>
                  <dd className="font-medium tabular-nums">{formatNumber(usage.ai.requests_this_month)}</dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-xs">Running now</dt>
                  <dd className="font-medium tabular-nums">
                    {usage.ai.in_flight.used} of {usage.ai.in_flight.limit}
                  </dd>
                </div>
              </dl>
              {usage.ai.requests_without_token_counts > 0 ? (
                <p className="text-muted-foreground text-xs">
                  {usage.ai.requests_without_token_counts} request(s) this month were answered by a
                  model that did not report token counts. Their tokens are not included above.
                </p>
              ) : null}
            </section>

            <section aria-labelledby="usage-rates" className="space-y-2 md:col-span-2">
              <h3 id="usage-rates" className="text-muted-foreground text-xs font-medium tracking-wide uppercase">
                Rate limits (per user)
              </h3>
              <ul className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                {usage.rate_limits.map((rule) => (
                  <li key={rule.bucket} className="flex justify-between gap-3">
                    <span>{BUCKET_LABELS[rule.bucket] ?? rule.bucket}</span>
                    <span className="text-muted-foreground tabular-nums">
                      {formatNumber(rule.limit)} per {windowLabel(rule.window_seconds)}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
