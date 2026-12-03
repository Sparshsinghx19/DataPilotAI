"use client";

import { useCallback, useEffect, useState } from "react";
import { Plus, Workflow } from "lucide-react";

import { ErrorNotice } from "@/components/knowledge/error-notice";
import { PipelineResult } from "@/components/pipelines/pipeline-result";
import { PlanForm } from "@/components/pipelines/plan-form";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  listPipelines,
  listVersions,
  type PipelineSummary,
  type PipelineVersion,
  type PlanResponse,
} from "@/lib/api/pipelines";
import { formatDate } from "@/lib/formatters";
import { cn } from "@/lib/utils";

const STATUS_DOT: Record<string, string> = {
  valid: "bg-emerald-500",
  invalid: "bg-destructive",
  clarification_required: "bg-amber-500",
  unsupported: "bg-muted-foreground",
};

export function PipelineBuilder() {
  const [pipelines, setPipelines] = useState<PipelineSummary[] | null>(null);
  const [listError, setListError] = useState<unknown>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [versions, setVersions] = useState<PipelineVersion[]>([]);
  const [shownVersion, setShownVersion] = useState<number | null>(null);
  const [versionError, setVersionError] = useState<unknown>(null);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    listPipelines(controller.signal)
      .then((data) => {
        setPipelines(data.items);
        // Deep link from the Operations Center (M7): /pipelines?pipeline=<id>&version=<n>
        const params = new URLSearchParams(window.location.search);
        const wanted = params.get("pipeline");
        if (wanted && data.items.some((p) => p.id === wanted)) {
          const v = Number(params.get("version"));
          setSelected((current) => current ?? wanted);
          if (Number.isInteger(v) && v > 0) setShownVersion((current) => current ?? v);
          window.history.replaceState(null, "", window.location.pathname);
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setListError(err);
      });
    return () => controller.abort();
  }, [refresh]);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    listVersions(selected, controller.signal)
      .then((data) => {
        setVersions(data.items);
        setVersionError(null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setVersionError(err);
      });
    return () => controller.abort();
  }, [selected, refresh]);

  const open = useCallback((id: string | null) => {
    setVersions([]);
    setShownVersion(null);
    setSelected(id);
  }, []);

  const handlePlanned = useCallback((result: PlanResponse) => {
    setVersions([result.version]);
    setShownVersion(result.version.version);
    setSelected(result.pipeline.id);
    setRefresh((n) => n + 1);
  }, []);

  const current = selected ? pipelines?.find((p) => p.id === selected) : undefined;
  const latest = versions[0];
  const version = versions.find((v) => v.version === (shownVersion ?? latest?.version)) ?? latest;

  return (
    <div className="grid gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
      <aside aria-label="Saved pipelines" className="space-y-3">
        <Button className="w-full" variant={selected ? "outline" : "default"} onClick={() => open(null)}>
          <Plus className="size-4" aria-hidden />
          New plan
        </Button>
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">Saved pipelines</CardTitle>
          </CardHeader>
          <CardContent className="px-2">
            {listError ? (
              <ErrorNotice error={listError} fallback="Could not load pipelines." />
            ) : pipelines === null ? (
              <p className="text-muted-foreground px-2 text-sm">Loading…</p>
            ) : pipelines.length === 0 ? (
              <p className="text-muted-foreground px-2 text-sm">No pipelines yet.</p>
            ) : (
              <ul className="space-y-0.5">
                {pipelines.map((p) => (
                  <li key={p.id}>
                    <button
                      type="button"
                      onClick={() => open(p.id)}
                      aria-current={p.id === selected ? "true" : undefined}
                      className={cn(
                        "hover:bg-muted/60 w-full rounded-md px-2 py-1.5 text-left",
                        p.id === selected && "bg-muted",
                      )}
                    >
                      <span className="flex items-center gap-2">
                        <span
                          className={cn("size-2 shrink-0 rounded-full", STATUS_DOT[p.latest_status ?? ""] ?? "bg-muted-foreground")}
                          aria-hidden
                        />
                        <span className="truncate font-mono text-xs font-medium">{p.name}</span>
                      </span>
                      <span className="text-muted-foreground block pl-4 text-[11px]">
                        v{p.latest_version} · {formatDate(p.updated_at)}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </aside>

      <section aria-live="polite" className="min-w-0">
        {!selected ? (
          <PlanForm onPlanned={handlePlanned} />
        ) : versionError ? (
          <ErrorNotice error={versionError} fallback="Could not load this pipeline." />
        ) : !version ? (
          <Card>
            <CardContent className="text-muted-foreground flex items-center gap-2 py-10 text-sm">
              <Workflow className="size-4" aria-hidden /> Loading {current?.name ?? "pipeline"}…
            </CardContent>
          </Card>
        ) : (
          <PipelineResult
            key={`${version.pipeline_id}-${version.version}`}
            version={version}
            versions={versions}
            latestVersion={latest?.version ?? version.version}
            onSelectVersion={setShownVersion}
            onRevised={handlePlanned}
          />
        )}
      </section>
    </div>
  );
}
