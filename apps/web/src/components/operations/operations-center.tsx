"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo, useState } from "react";

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { getAlertCounts } from "@/lib/api/operations";

import { AlertsTab } from "./alerts-tab";
import { ExecutionsTab } from "./executions-tab";
import { RANGES, rangeFor, type RangeKey } from "./format";
import { LineageTab } from "./lineage-tab";
import { OverviewTab } from "./overview-tab";
import { QualityTab } from "./quality-tab";
import { SchedulesTab } from "./schedules-tab";
import { NativeSelect } from "./shared";
import { usePolling } from "./use-polling";

export const TABS = ["overview", "executions", "schedules", "lineage", "quality", "alerts"] as const;
export type Tab = (typeof TABS)[number];
const LABELS: Record<Tab, string> = {
  overview: "Overview",
  executions: "Executions",
  schedules: "Schedules",
  lineage: "Lineage",
  quality: "Quality",
  alerts: "Alerts",
};
const RANGED: ReadonlySet<Tab> = new Set(["overview", "executions", "quality"]);

/**
 * Client root of /operations. Tab, range and deep-link targets live in the URL so views can be
 * linked from the Pipeline Builder, Datasets and alerts. Reads useSearchParams, so the page wraps
 * it in <Suspense>.
 */
export function OperationsCenter() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const tab = (TABS as readonly string[]).includes(params.get("tab") ?? "") ? (params.get("tab") as Tab) : "overview";
  const rangeKey = (RANGES.some((r) => r.key === params.get("range")) ? params.get("range") : "7d") as RangeKey;
  // The range is anchored when chosen (not on every render) so polling compares like with like.
  const [anchor, setAnchor] = useState(() => Date.now());
  const range = useMemo(() => rangeFor(rangeKey, new Date(anchor)), [rangeKey, anchor]);
  const counts = usePolling((s) => getAlertCounts(s), [], 30_000);

  const navigate = useCallback(
    (next: Record<string, string | null>, replaceAll = false) => {
      const q = new URLSearchParams(replaceAll ? "" : params.toString());
      if (replaceAll && params.get("range")) q.set("range", params.get("range") as string);
      for (const [k, v] of Object.entries(next)) {
        if (v === null) q.delete(k);
        else q.set(k, v);
      }
      router.replace(`${pathname}?${q.toString()}`, { scroll: false });
    },
    [params, pathname, router],
  );

  const get = (k: string) => params.get(k) ?? undefined;
  const open = counts.data?.open ?? 0;

  return (
    <Tabs value={tab} onValueChange={(v) => navigate({ tab: v }, true)} className="gap-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <TabsList className="h-auto flex-wrap justify-start group-data-horizontal/tabs:h-auto">
          {TABS.map((t) => (
            <TabsTrigger key={t} value={t} className="px-3">
              {LABELS[t]}
              {t === "alerts" && open > 0 ? (
                <span className="bg-destructive text-destructive-foreground ml-1.5 rounded-full px-1.5 text-[10px] leading-4 tabular-nums" aria-label={`${open} open`}>
                  {open}
                </span>
              ) : null}
            </TabsTrigger>
          ))}
        </TabsList>
        {RANGED.has(tab) ? (
          <NativeSelect
            label="Period"
            value={rangeKey}
            onChange={(v) => {
              setAnchor(Date.now());
              navigate({ range: v });
            }}
            options={RANGES.map((r) => ({ value: r.key, label: r.label }))}
            className="w-40"
          />
        ) : null}
      </div>

      <TabsContent value="overview">{tab === "overview" ? <OverviewTab range={range} /> : null}</TabsContent>
      <TabsContent value="executions">
        {tab === "executions" ? (
          <ExecutionsTab
            key={`${get("pipeline_id")}-${get("dataset_id")}-${get("schedule_id")}-${get("status")}`}
            range={range}
            initial={{
              pipeline_id: get("pipeline_id"),
              dataset_id: get("dataset_id"),
              schedule_id: get("schedule_id"),
              status: get("status"),
              execution: get("execution"),
            }}
          />
        ) : null}
      </TabsContent>
      <TabsContent value="schedules">
        {tab === "schedules" ? <SchedulesTab key={get("schedule")} initial={{ schedule: get("schedule"), pipeline_id: get("pipeline_id") }} /> : null}
      </TabsContent>
      <TabsContent value="lineage">
        {tab === "lineage" ? <LineageTab key={`${get("kind")}-${get("id")}`} initial={{ kind: get("kind"), id: get("id") }} /> : null}
      </TabsContent>
      <TabsContent value="quality">
        {tab === "quality" ? <QualityTab range={range} initial={{ pipeline_id: get("pipeline_id") }} /> : null}
      </TabsContent>
      <TabsContent value="alerts">{tab === "alerts" ? <AlertsTab onCountsChanged={counts.refresh} /> : null}</TabsContent>
    </Tabs>
  );
}
