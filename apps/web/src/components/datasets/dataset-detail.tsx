"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Database,
  FileSpreadsheet,
  GitBranch,
  LayoutDashboard,
  Play,
  ShieldCheck,
  Sparkles,
  Table2,
  Workflow,
  type LucideIcon,
} from "lucide-react";

import { CopyButton, Skeleton } from "@/components/common/feedback";
import { DatasetIntelligence } from "@/components/intelligence/dataset-intelligence";
import { usePageCrumb } from "@/components/layout/app-shell";
import { LineageTab } from "@/components/operations/lineage-tab";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import { getDatasetPreview, getDatasetQuality, getDatasetSchema } from "@/lib/api/datasets";
import type { Dataset, DatasetPreviewResponse, DatasetQualityResponse, DatasetSchemaResponse } from "@/lib/api/types";
import { formatBytes, formatDate, formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

import { ColumnType } from "./column-type";
import { DatasetPreviewTable } from "./dataset-preview-table";
import { DatasetQualityView } from "./dataset-quality-view";
import { DatasetSchemaTable } from "./dataset-schema-table";

interface DatasetDetailProps {
  dataset: Dataset;
  onBack: () => void;
}

type TabType = "overview" | "preview" | "schema" | "quality" | "intelligence" | "lineage";

const TABS: { key: TabType; label: string; icon: LucideIcon }[] = [
  { key: "overview", label: "Overview", icon: LayoutDashboard },
  { key: "preview", label: "Preview", icon: Table2 },
  { key: "schema", label: "Schema", icon: Database },
  { key: "quality", label: "Quality", icon: ShieldCheck },
  { key: "intelligence", label: "Intelligence", icon: Sparkles },
  { key: "lineage", label: "Lineage", icon: GitBranch },
];

function Overview({
  dataset,
  schema,
  quality,
  onTab,
}: {
  dataset: Dataset;
  schema: DatasetSchemaResponse;
  quality: DatasetQualityResponse;
  onTab: (t: TabType) => void;
}) {
  const byType = useMemo(() => {
    const m = new Map<string, number>();
    for (const c of schema.columns) m.set(c.inferred_type, (m.get(c.inferred_type) ?? 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [schema]);
  const cols = Object.keys(quality.null_percentages);
  const worst = [...cols].sort((a, b) => (quality.null_percentages[b] ?? 0) - (quality.null_percentages[a] ?? 0)).filter((c) => (quality.null_percentages[c] ?? 0) > 0).slice(0, 5);
  const coercion = Object.entries(quality.coercion_errors).filter(([, v]) => v > 0);
  const palette = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)", "var(--chart-4)", "var(--chart-5)"];
  const total = schema.columns.length || 1;

  return (
    <div className="grid gap-4 xl:grid-cols-3">
      <section className="bg-card ring-foreground/[0.07] shadow-card rounded-xl p-5 ring-1">
        <h3 className="text-sm font-semibold">Column types</h3>
        <p className="text-muted-foreground text-xs">Inferred at ingestion from the file.</p>
        <div className="mt-4 flex h-3 overflow-hidden rounded-full" role="img" aria-label={byType.map(([t, n]) => `${n} ${t}`).join(", ")}>
          {byType.map(([t, n], i) => (
            <div key={t} className="animate-grow-x origin-left" style={{ width: `${(n / total) * 100}%`, background: palette[i % palette.length] }} />
          ))}
        </div>
        <ul className="mt-3 space-y-1.5 text-[13px]">
          {byType.map(([t, n], i) => (
            <li key={t} className="flex items-center gap-2">
              <span className="size-2.5 rounded-sm" style={{ background: palette[i % palette.length] }} aria-hidden />
              <ColumnType type={t} />
              <span className="text-muted-foreground ml-auto tabular-nums">{n} column(s)</span>
            </li>
          ))}
        </ul>
      </section>

      <section className="bg-card ring-foreground/[0.07] shadow-card rounded-xl p-5 ring-1">
        <div className="flex items-start justify-between">
          <div>
            <h3 className="text-sm font-semibold">Completeness</h3>
            <p className="text-muted-foreground text-xs">Columns with the most missing values.</p>
          </div>
          <button type="button" className="text-primary text-xs font-medium" onClick={() => onTab("quality")}>
            Full profile
          </button>
        </div>
        {worst.length === 0 ? (
          <p className="text-success mt-6 text-sm font-medium">No column has missing values.</p>
        ) : (
          <ul className="mt-4 space-y-2.5">
            {worst.map((c) => {
              const p = quality.null_percentages[c] ?? 0;
              return (
                <li key={c} className="text-[13px]">
                  <div className="flex justify-between gap-2">
                    <span className="truncate font-mono text-xs">{c}</span>
                    <span className="text-warning text-xs font-medium tabular-nums">{p.toFixed(1)}% null</span>
                  </div>
                  <div className="bg-muted mt-1 h-1.5 overflow-hidden rounded-full">
                    <div className="bg-warning animate-grow-x h-full origin-left rounded-full" style={{ width: `${Math.max(1, p)}%` }} />
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        <dl className="mt-4 grid grid-cols-2 gap-3 border-t pt-3 text-[13px]">
          <div>
            <dt className="text-muted-foreground text-xs">Duplicate rows</dt>
            <dd className="font-medium tabular-nums">{formatNumber(quality.duplicate_row_count)}</dd>
          </div>
          <div>
            <dt className="text-muted-foreground text-xs">Coercion errors</dt>
            <dd className="font-medium tabular-nums">{coercion.length ? `${coercion.reduce((n, [, v]) => n + v, 0).toLocaleString()} in ${coercion.length} col(s)` : "None"}</dd>
          </div>
        </dl>
      </section>

      <section className="bg-card ring-foreground/[0.07] shadow-card rounded-xl p-5 ring-1">
        <h3 className="text-sm font-semibold">Use this dataset</h3>
        <ul className="mt-3 space-y-2">
          {[
            { href: "/pipelines?new=1", label: "Plan a pipeline", hint: "Choose this dataset as the planning source", icon: Workflow },
            { href: `/operations?tab=executions&dataset_id=${dataset.id}`, label: "Runs that read it", hint: "Execution history in Operations", icon: Play },
            { href: `/operations?tab=lineage&kind=dataset&id=${dataset.id}`, label: "Full lineage view", hint: "Upstream and downstream in Operations", icon: GitBranch },
          ].map((l) => (
            <li key={l.label}>
              <Link href={l.href} className="group/l hover:border-primary/40 hover:bg-primary/[0.03] flex items-center gap-3 rounded-lg border p-3 transition-colors">
                <l.icon className="text-primary size-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium">{l.label}</span>
                  <span className="text-muted-foreground block text-xs">{l.hint}</span>
                </span>
                <ArrowRight className="text-muted-foreground size-3.5 transition-transform group-hover/l:translate-x-0.5" aria-hidden />
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

export function DatasetDetail({ dataset, onBack }: DatasetDetailProps) {
  const [activeTab, setActiveTab] = useState<TabType>("overview");
  // Heavy tabs mount on first visit and then stay mounted, so their state survives tab switches.
  const [visited, setVisited] = useState<Set<TabType>>(new Set(["overview"]));
  const [preview, setPreview] = useState<DatasetPreviewResponse | null>(null);
  const [schema, setSchema] = useState<DatasetSchemaResponse | null>(null);
  const [quality, setQuality] = useState<DatasetQualityResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  usePageCrumb(dataset.name);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      getDatasetPreview(dataset.id, 50, controller.signal),
      getDatasetSchema(dataset.id, controller.signal),
      getDatasetQuality(dataset.id, controller.signal),
    ])
      .then(([p, s, q]) => {
        setPreview(p);
        setSchema(s);
        setQuality(q);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof ApiError ? err.message : "Failed to load dataset details.");
      });
    return () => controller.abort();
  }, [dataset.id]);

  const types = useMemo(() => (schema ? Object.fromEntries(schema.columns.map((c) => [c.name, c.inferred_type])) : undefined), [schema]);
  const loading = !error && (!preview || !schema || !quality);
  const go = (t: TabType) => {
    setActiveTab(t);
    setVisited((v) => (v.has(t) ? v : new Set(v).add(t)));
  };

  return (
    <div className="space-y-5">
      <header className="bg-card ring-foreground/[0.07] shadow-card animate-fade-up overflow-hidden rounded-xl ring-1">
        <div className="relative px-5 pt-4">
          <div className="brand-gradient pointer-events-none absolute -top-20 right-10 size-48 rounded-full opacity-[0.08] blur-3xl" aria-hidden />
          <Button variant="ghost" size="sm" onClick={onBack} className="text-muted-foreground -ml-2 h-7 gap-1.5">
            <ArrowLeft className="size-3.5" aria-hidden />
            All datasets
          </Button>
          <div className="mt-2 flex flex-wrap items-start gap-x-6 gap-y-3">
            <div className="flex min-w-[min(100%,22rem)] flex-1 items-start gap-3">
              <span className={cn("flex size-11 shrink-0 items-center justify-center rounded-xl", dataset.source_execution_id ? "bg-signal/12 text-signal" : "bg-primary/10 text-primary")}>
                {dataset.source_execution_id ? <Workflow className="size-5" aria-hidden /> : <FileSpreadsheet className="size-5" aria-hidden />}
              </span>
              <div className="min-w-0">
                <h2 className="font-mono text-lg font-semibold tracking-tight break-all">{dataset.name}</h2>
                <p className="text-muted-foreground mt-0.5 flex flex-wrap items-center gap-x-1 text-xs">
                  {dataset.original_filename} · added {formatDate(dataset.created_at)} · id <code>{dataset.id.slice(0, 8)}</code>
                  <CopyButton value={dataset.id} label="Copy dataset id" iconOnly className="py-0.5" />
                </p>
                {dataset.source_execution_id ? (
                  <Link className="text-primary mt-1 inline-block text-xs font-medium underline-offset-4 hover:underline" href={`/operations?tab=executions&execution=${dataset.source_execution_id}`}>
                    Output of pipeline execution {dataset.source_execution_id.slice(0, 8)}
                  </Link>
                ) : null}
              </div>
            </div>
            <dl className="grid shrink-0 grid-cols-3 gap-2 text-center">
              {[
                ["Records", formatNumber(dataset.row_count)],
                ["Columns", formatNumber(dataset.column_count)],
                ["Size", formatBytes(dataset.file_size_bytes)],
              ].map(([k, v]) => (
                <div key={k} className="bg-muted/40 rounded-lg border px-3 py-2">
                  <dt className="text-muted-foreground text-[11px]">{k}</dt>
                  <dd className="text-base font-semibold tabular-nums">{v}</dd>
                </div>
              ))}
            </dl>
          </div>
          <div role="tablist" aria-label="Dataset views" className="mt-4 -mb-px flex gap-1 overflow-x-auto border-b">
            {TABS.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={activeTab === t.key}
                onClick={() => go(t.key)}
                className={cn(
                  "flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-[13px] font-medium transition-colors",
                  activeTab === t.key ? "border-primary text-foreground" : "text-muted-foreground hover:text-foreground border-transparent",
                )}
              >
                <t.icon className="size-3.5" aria-hidden />
                {t.label}
              </button>
            ))}
          </div>
        </div>
      </header>

      {error && activeTab !== "intelligence" && activeTab !== "lineage" ? (
        <div className="border-destructive/20 bg-destructive/5 text-destructive rounded-xl border p-4 text-sm">
          <p className="font-medium">Error loading dataset details</p>
          <p className="mt-1 text-xs">{error}</p>
        </div>
      ) : null}

      <div role="tabpanel" className="animate-fade-in" key={activeTab === "intelligence" || activeTab === "lineage" ? "lazy" : activeTab}>
        {loading && ["overview", "preview", "schema", "quality"].includes(activeTab) ? (
          <div className="grid gap-4 xl:grid-cols-3">
            <Skeleton className="h-56 w-full rounded-xl" />
            <Skeleton className="h-56 w-full rounded-xl" />
            <Skeleton className="h-56 w-full rounded-xl" />
            <span className="sr-only">Loading dataset profile and preview…</span>
          </div>
        ) : null}
        {!loading && schema && quality && activeTab === "overview" ? <Overview dataset={dataset} schema={schema} quality={quality} onTab={go} /> : null}
        {!loading && preview && activeTab === "preview" ? <DatasetPreviewTable preview={preview} types={types} /> : null}
        {!loading && schema && activeTab === "schema" ? <DatasetSchemaTable columns={schema.columns} /> : null}
        {!loading && quality && activeTab === "quality" ? <DatasetQualityView quality={quality} types={types} /> : null}
      </div>
      {visited.has("intelligence") ? (
        <div hidden={activeTab !== "intelligence"}>
          <DatasetIntelligence datasetId={dataset.id} />
        </div>
      ) : null}
      {visited.has("lineage") ? (
        <div hidden={activeTab !== "lineage"}>
          <LineageTab initial={{ kind: "dataset", id: dataset.id }} />
        </div>
      ) : null}
    </div>
  );
}
