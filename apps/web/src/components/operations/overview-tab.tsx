"use client";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  getActivity,
  getHealth,
  getOverview,
  getPipelineHealth,
  type Activity,
  type Health,
  type Overview,
  type PipelineHealth,
} from "@/lib/api/operations";

import { StackedBars, StatTile, type Segment } from "./charts";
import { count, ms, pct, relative } from "./format";
import { ComponentState, Empty, ErrorNote, OpsLink, RunStatus, Updated } from "./shared";
import { usePolling } from "./use-polling";

const SEGMENTS: Segment[] = [
  { key: "succeeded", label: "Succeeded", color: "var(--viz-good)" },
  { key: "warnings", label: "With warnings", color: "var(--viz-warning)" },
  { key: "failed", label: "Failed or timed out", color: "var(--viz-critical)" },
  { key: "active", label: "Queued or running", color: "var(--viz-active)" },
  { key: "cancelled", label: "Cancelled", color: "var(--viz-neutral)" },
];

function bucketLabel(iso: string, bucketSeconds: number): string {
  const d = new Date(iso);
  return bucketSeconds < 86_400
    ? d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function OverviewTab({ range }: { range: { start: string; end: string } }) {
  const key = [range.start.slice(0, 16), range.end.slice(0, 15)];
  const overview = usePolling<Overview>((s) => getOverview(range, s), key);
  const activity = usePolling<Activity>((s) => getActivity(range, s), key, 30_000);
  const pipelines = usePolling<PipelineHealth[]>((s) => getPipelineHealth(range, s), key, 30_000);
  const health = usePolling<Health>((s) => getHealth(s), [], 20_000);
  const o = overview.data;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <ErrorNote message={overview.error} />
        <span className="ml-auto">
          <Updated at={overview.updatedAt} onRefresh={() => { overview.refresh(); activity.refresh(); pipelines.refresh(); health.refresh(); }} />
        </span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile
          label="Runs"
          value={o ? count(o.total) : "…"}
          sub={o ? `${count(o.queued + o.running)} queued or running` : null}
        />
        <StatTile
          label="Success rate"
          value={o ? pct(o.success_rate) : "…"}
          sub={
            o
              ? o.success_rate_denominator
                ? `of ${count(o.success_rate_denominator)} finished runs (cancelled excluded)`
                : "No finished runs in this period"
              : null
          }
        />
        <StatTile
          label="Median duration"
          value={o ? ms(o.duration_median_ms) : "…"}
          sub={
            o
              ? o.duration_samples < 3
                ? `Needs 3 measured runs (${o.duration_samples} so far)`
                : `P95 ${o.duration_p95_ms === null ? "needs 20 runs" : ms(o.duration_p95_ms)} · ${o.duration_samples} runs`
              : null
          }
        />
        <StatTile
          label="Rejection rate"
          value={o ? pct(o.rejection_rate, 2) : "…"}
          sub={
            o
              ? o.rejected_rows === null
                ? "No measured rows yet"
                : `${count(o.rejected_rows)} rejected of ${count(o.input_rows)} input rows`
              : null
          }
        />
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <StatTile
          label="Failed or timed out"
          value={o ? count(o.failed + o.timed_out) : "…"}
          sub={<OpsLink tab="executions" params={{ status: "failed" }}>View failed runs</OpsLink>}
        />
        <StatTile
          label="Open alerts"
          value={o ? count(o.alerts.open) : "…"}
          sub={
            o ? (
              <OpsLink tab="alerts">
                {o.alerts.by_severity.critical ?? 0} critical · {o.alerts.acknowledged} acknowledged
              </OpsLink>
            ) : null
          }
        />
        <StatTile
          label="Schedules"
          value={o ? count((o.schedules.active ?? 0) + (o.schedules.blocked ?? 0) + (o.schedules.paused ?? 0)) : "…"}
          sub={
            o ? (
              <OpsLink tab="schedules">
                {o.schedules.active ?? 0} active · {o.schedules.blocked ?? 0} blocked · {o.schedules.paused ?? 0} paused
              </OpsLink>
            ) : null
          }
        />
      </div>

      <Card>
        <CardContent className="pt-6">
          {activity.data ? (
            <StackedBars
              title="Runs over time"
              segments={SEGMENTS}
              data={activity.data.points.map((p) => ({
                key: p.start,
                label: bucketLabel(p.start, activity.data!.bucket_seconds),
                values: {
                  succeeded: p.succeeded,
                  warnings: p.warnings,
                  failed: p.failed,
                  active: p.active,
                  cancelled: p.cancelled,
                },
              }))}
            />
          ) : (
            <ErrorNote message={activity.error} />
          )}
        </CardContent>
      </Card>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="text-base">Pipeline health</CardTitle>
            <CardDescription>Runs per pipeline in this period, from recorded executions.</CardDescription>
          </CardHeader>
          <CardContent>
            {pipelines.data && pipelines.data.length === 0 ? (
              <Empty>No pipeline ran in this period.</Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Pipeline</TableHead>
                    <TableHead className="text-right">Runs</TableHead>
                    <TableHead className="text-right">Success</TableHead>
                    <TableHead>Last run</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(pipelines.data ?? []).map((p) => (
                    <TableRow key={p.pipeline_id}>
                      <TableCell className="max-w-[240px] truncate">
                        <OpsLink tab="executions" params={{ pipeline_id: p.pipeline_id }}>
                          {p.name}
                        </OpsLink>
                      </TableCell>
                      <TableCell className="text-right tabular-nums">{p.runs}</TableCell>
                      <TableCell className="text-right tabular-nums">{pct(p.success_rate, 0)}</TableCell>
                      <TableCell className="space-x-2 text-xs">
                        <RunStatus status={p.last_status} />
                        <span className="text-muted-foreground">{relative(p.last_run_at)}</span>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Infrastructure</CardTitle>
            <CardDescription>Reported by the services themselves; no host details are shown.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            <ErrorNote message={health.error} />
            {health.data ? (
              <>
                {(
                  [
                    ["Database", health.data.database],
                    ["Queue", health.data.queue],
                    ["Execution worker", health.data.worker],
                    ["Scheduler", health.data.scheduler],
                    ["Sandbox runner", health.data.runner],
                  ] as const
                ).map(([label, c]) => (
                  <div key={label} className="flex items-center justify-between gap-2">
                    <span>{label}</span>
                    <span className="text-xs">
                      <ComponentState status={c.status} />
                      {c.last_seen_seconds !== undefined && c.last_seen_seconds !== null ? (
                        <span className="text-muted-foreground ml-1">· {c.last_seen_seconds}s ago</span>
                      ) : null}
                    </span>
                  </div>
                ))}
                <div className="text-muted-foreground border-t pt-2 text-xs">
                  {health.data.workspace.runs_waiting_for_retry} waiting for an infrastructure retry ·{" "}
                  {health.data.workspace.undispatched_runs} not yet dispatched · {health.data.workspace.stale_runs} stale
                </div>
              </>
            ) : null}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
