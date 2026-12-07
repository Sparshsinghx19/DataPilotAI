"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { PanelLeftClose, PanelLeftOpen, Plus, Search, Workflow, X } from "lucide-react";

import { Skeleton } from "@/components/common/feedback";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { usePageCrumb } from "@/components/layout/app-shell";
import { useStoredFlag } from "@/components/layout/theme";
import { PipelineResult } from "@/components/pipelines/pipeline-result";
import { PlanForm } from "@/components/pipelines/plan-form";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  listPipelines,
  listVersions,
  type PipelineSummary,
  type PipelineVersion,
  type PlanResponse,
} from "@/lib/api/pipelines";
import { relative } from "@/components/operations/format";
import { cn } from "@/lib/utils";

const STATUS_DOT: Record<string, string> = {
  valid: "bg-success",
  invalid: "bg-destructive",
  clarification_required: "bg-warning",
  unsupported: "bg-muted-foreground",
};

type Filter = "all" | "valid" | "attention";
const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "valid", label: "Valid" },
  { key: "attention", label: "Needs work" },
];

function PipelineList({
  pipelines,
  error,
  selected,
  onOpen,
}: {
  pipelines: PipelineSummary[] | null;
  error: unknown;
  selected: string | null;
  onOpen: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (pipelines ?? []).filter(
      (p) =>
        (!q || p.name.toLowerCase().includes(q)) &&
        (filter === "all" || (filter === "valid" ? p.latest_status === "valid" : p.latest_status !== "valid")),
    );
  }, [pipelines, query, filter]);

  return (
    <div className="bg-card ring-foreground/[0.07] shadow-card flex min-h-0 flex-col overflow-hidden rounded-xl ring-1 lg:min-h-[19rem] lg:flex-1">
      <div className="shrink-0 space-y-2.5 border-b p-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Saved pipelines</h2>
          {pipelines?.length ? (
            <span className="bg-muted text-muted-foreground rounded-full px-2 py-0.5 text-xs font-medium tabular-nums">
              {shown.length === pipelines.length ? pipelines.length : `${shown.length} / ${pipelines.length}`}
            </span>
          ) : null}
        </div>
        <label className="relative block">
          <span className="sr-only">Search pipelines</span>
          <Search className="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2" aria-hidden />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by name"
            className="bg-background focus-visible:ring-ring/40 focus-visible:border-ring h-8 w-full rounded-md border pr-7 pl-8 text-[13px] outline-none focus-visible:ring-3"
          />
          {query ? (
            <button type="button" onClick={() => setQuery("")} className="text-muted-foreground hover:text-foreground absolute top-1/2 right-1.5 -translate-y-1/2 rounded p-0.5" aria-label="Clear search">
              <X className="size-3.5" aria-hidden />
            </button>
          ) : null}
        </label>
        <div className="bg-muted flex gap-0.5 rounded-md p-0.5" role="radiogroup" aria-label="Filter by status">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              type="button"
              role="radio"
              aria-checked={filter === f.key}
              onClick={() => setFilter(f.key)}
              className={cn(
                "flex-1 rounded px-1.5 py-1 text-xs font-medium whitespace-nowrap transition-colors",
                filter === f.key ? "bg-background text-foreground shadow-card" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>
      <div className="max-h-72 min-h-0 overflow-y-auto overscroll-contain p-2 lg:max-h-none lg:flex-1">
        {error ? (
          <ErrorNotice error={error} fallback="Could not load pipelines." />
        ) : pipelines === null ? (
          <ul className="space-y-1 p-1" aria-label="Loading pipelines">
            {[0, 1, 2].map((i) => (
              <li key={i} className="space-y-1.5 rounded-lg px-2.5 py-2">
                <Skeleton className="h-3.5 w-3/4" />
                <Skeleton className="h-3 w-1/2" />
              </li>
            ))}
            <li className="sr-only">Loading…</li>
          </ul>
        ) : pipelines.length === 0 ? (
          <div className="px-3 py-6 text-center">
            <Workflow className="text-muted-foreground/60 mx-auto mb-2 size-6" aria-hidden />
            <p className="text-sm font-medium">No pipelines yet</p>
            <p className="text-muted-foreground mt-1 text-[13px] leading-relaxed">Plans you generate are saved here with their versions.</p>
          </div>
        ) : shown.length === 0 ? (
          <p className="text-muted-foreground px-3 py-6 text-center text-[13px]">No pipelines match.</p>
        ) : (
          <ul className="space-y-0.5">
            {shown.map((p) => {
              const active = p.id === selected;
              return (
                <li key={p.id}>
                  <button
                    type="button"
                    onClick={() => onOpen(p.id)}
                    aria-current={active ? "true" : undefined}
                    title={p.name}
                    className={cn(
                      "relative w-full rounded-lg px-2.5 py-2 text-left transition-[background-color,box-shadow] duration-150",
                      "focus-visible:ring-ring/50 outline-none focus-visible:ring-3",
                      active ? "bg-primary/[0.08] ring-primary/25 ring-1" : "hover:bg-muted/70",
                    )}
                  >
                    {active ? <span className="bg-primary absolute top-2 bottom-2 left-0 w-0.5 rounded-full" aria-hidden /> : null}
                    <span className="flex items-center gap-2">
                      <span className={cn("size-2 shrink-0 rounded-full", STATUS_DOT[p.latest_status ?? ""] ?? "bg-muted-foreground")} aria-hidden />
                      <span className={cn("truncate font-mono text-[13px] font-medium", active && "text-primary")}>{p.name}</span>
                    </span>
                    <span className="text-muted-foreground mt-0.5 block pl-4 text-xs">
                      v{p.latest_version} · {p.source_kind === "schema" ? "schema-only" : "dataset"} · {relative(p.updated_at)}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}

const DESKTOP = "(min-width: 1024px)";
function subscribeDesktop(onChange: () => void) {
  const mq = window.matchMedia(DESKTOP);
  mq.addEventListener("change", onChange);
  return () => mq.removeEventListener("change", onChange);
}
/** True on the lg layout, where the saved-pipelines column is sticky and can hold the plan summary. */
function useIsDesktop(): boolean {
  return useSyncExternalStore(subscribeDesktop, () => window.matchMedia(DESKTOP).matches, () => false);
}

export function PipelineBuilder() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [pipelines, setPipelines] = useState<PipelineSummary[] | null>(null);
  const [listError, setListError] = useState<unknown>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [versions, setVersions] = useState<PipelineVersion[]>([]);
  const [shownVersion, setShownVersion] = useState<number | null>(null);
  const [versionError, setVersionError] = useState<unknown>(null);
  const [refresh, setRefresh] = useState(0);
  const [collapsed, setCollapsed] = useStoredFlag("dp-studio-list-collapsed", false);
  const [summarySlot, setSummarySlot] = useState<HTMLDivElement | null>(null);
  const isDesktop = useIsDesktop();

  useEffect(() => {
    const controller = new AbortController();
    listPipelines(controller.signal)
      .then((data) => setPipelines(data.items))
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setListError(err);
      });
    return () => controller.abort();
  }, [refresh]);

  const open = useCallback((id: string | null) => {
    setVersions([]);
    setShownVersion(null);
    setVersionError(null);
    setSelected(id);
  }, []);

  // Deep links (Operations Center, command palette, dashboard): ?pipeline=<id>&version=<n>, ?new=1.
  // Applied during render when the URL carries them (no effect cascade); the effect below only
  // cleans the address bar, an external system.
  const wanted = params.get("pipeline");
  const isNew = params.get("new") === "1";
  const link = wanted || isNew ? params.toString() : null;
  const [appliedLink, setAppliedLink] = useState<string | null>(null);
  if (link !== appliedLink) {
    setAppliedLink(link);
    if (isNew) open(null);
    else if (wanted) {
      open(wanted);
      const v = Number(params.get("version"));
      if (Number.isInteger(v) && v > 0) setShownVersion(v);
    }
  }
  useEffect(() => {
    if (link) router.replace(pathname, { scroll: false });
  }, [link, pathname, router]);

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

  const handlePlanned = useCallback((result: PlanResponse) => {
    setVersions([result.version]);
    setShownVersion(result.version.version);
    setSelected(result.pipeline.id);
    setRefresh((n) => n + 1);
  }, []);

  const current = selected ? pipelines?.find((p) => p.id === selected) : undefined;
  const latest = versions[0];
  const version = versions.find((v) => v.version === (shownVersion ?? latest?.version)) ?? latest;
  usePageCrumb(selected ? (current?.name ?? "Pipeline") : "New plan");

  return (
    <div
      className={cn(
        "density-comfortable grid items-start gap-6 transition-[grid-template-columns] duration-300",
        collapsed ? "lg:grid-cols-[3rem_minmax(0,1fr)]" : "lg:grid-cols-[17rem_minmax(0,1fr)] xl:grid-cols-[18.5rem_minmax(0,1fr)]",
      )}
    >
      {/* Sticky on desktop: stays in view while the plan scrolls; the list scrolls inside it. */}
      <aside aria-label="Saved pipelines" className="flex flex-col gap-3 lg:sticky lg:top-[4.5rem] lg:max-h-[calc(100svh-5.5rem)] lg:overflow-y-auto lg:overscroll-contain">
        {collapsed ? (
          <div className="hidden flex-col items-center gap-2 lg:flex">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button size="icon" variant="outline" onClick={() => setCollapsed(false)} aria-label="Show saved pipelines">
                  <PanelLeftOpen className="size-4" aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="right">Show saved pipelines</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button size="icon" variant={selected ? "outline" : "default"} onClick={() => open(null)} aria-label="New plan">
                  <Plus className="size-4" aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="right">New plan</TooltipContent>
            </Tooltip>
          </div>
        ) : null}
        <div className={cn("flex min-h-0 flex-col gap-3 lg:min-h-[23rem] lg:flex-1", collapsed && "lg:hidden")}>
          <div className="flex shrink-0 gap-2">
            <Button size="lg" className="flex-1" variant={selected ? "outline" : "default"} onClick={() => open(null)}>
              <Plus className="size-4" aria-hidden />
              New plan
            </Button>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button size="icon-lg" variant="ghost" className="hidden lg:inline-flex" onClick={() => setCollapsed(true)} aria-label="Hide saved pipelines">
                  <PanelLeftClose className="size-4" aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Hide the list for more room</TooltipContent>
            </Tooltip>
          </div>
          <PipelineList pipelines={pipelines} error={listError} selected={selected} onOpen={open} />
        </div>
        {/* The open plan's summary is portalled here on desktop, below the saved pipelines. */}
        <div ref={setSummarySlot} className={cn("hidden shrink-0 empty:hidden", !collapsed && "lg:block")} />
      </aside>

      <section aria-live="polite" className="min-w-0">
        {!selected ? (
          <PlanForm onPlanned={handlePlanned} />
        ) : versionError ? (
          <ErrorNotice error={versionError} fallback="Could not load this pipeline." />
        ) : !version ? (
          <div className="space-y-4">
            <Skeleton className="h-40 w-full rounded-xl" />
            <Skeleton className="h-72 w-full rounded-xl" />
            <p className="sr-only">Loading {current?.name ?? "pipeline"}…</p>
          </div>
        ) : (
          <PipelineResult
            summarySlot={isDesktop && !collapsed ? summarySlot : null}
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
