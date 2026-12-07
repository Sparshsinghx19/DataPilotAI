"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { AlertCircle, HardDrive, Layers, Plus, RefreshCw, Workflow, X } from "lucide-react";

import { AnimatedNumber, Skeleton } from "@/components/common/feedback";
import { DatasetDetail } from "@/components/datasets/dataset-detail";
import { DatasetList } from "@/components/datasets/dataset-list";
import { DatasetUpload } from "@/components/datasets/dataset-upload";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import { listDatasets } from "@/lib/api/datasets";
import type { Dataset } from "@/lib/api/types";
import { formatBytes } from "@/lib/formatters";

function Stat({ icon: Icon, label, children, sub }: { icon: typeof Layers; label: string; children: React.ReactNode; sub: string }) {
  return (
    <div className="bg-card ring-foreground/[0.07] shadow-card animate-fade-up flex items-center gap-3.5 rounded-xl p-4 ring-1">
      <span className="bg-primary/10 text-primary flex size-10 shrink-0 items-center justify-center rounded-lg">
        <Icon className="size-5" aria-hidden />
      </span>
      <div className="min-w-0">
        <p className="text-muted-foreground text-xs font-medium">{label}</p>
        <p className="text-xl leading-tight font-semibold tracking-tight">{children}</p>
        <p className="text-muted-foreground truncate text-xs">{sub}</p>
      </div>
    </div>
  );
}

export function DatasetExplorer() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [datasets, setDatasets] = useState<Dataset[] | null>(null);
  const [selected, setSelected] = useState<Dataset | null>(null);
  const [showUpload, setShowUpload] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    listDatasets({ limit: 100 }, controller.signal)
      .then((r) => {
        setDatasets(r.items);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof ApiError ? err.message : "Unable to load datasets from the API.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refreshKey]);

  // Deep links: ?dataset=<id> (executions, palette, dashboard) and ?upload=1 (shell action).
  const wanted = params.get("dataset");
  const upload = params.get("upload") === "1";
  const link = (wanted && datasets) || upload ? params.toString() : null;
  const [appliedLink, setAppliedLink] = useState<string | null>(null);
  if (link !== appliedLink) {
    setAppliedLink(link);
    if (upload) {
      setSelected(null);
      setShowUpload(true);
    } else if (wanted) {
      const match = datasets?.find((d) => d.id === wanted);
      if (match) setSelected(match);
    }
  }
  useEffect(() => {
    if (link) router.replace(pathname, { scroll: false });
  }, [link, pathname, router]);

  const refresh = () => {
    setLoading(true);
    setRefreshKey((k) => k + 1);
  };

  const handleUploadSuccess = (d: Dataset) => {
    setShowUpload(false);
    setDatasets((prev) => [d, ...(prev ?? []).filter((x) => x.id !== d.id)]);
    setSelected(d);
  };

  if (selected) {
    return <DatasetDetail key={selected.id} dataset={selected} onBack={() => setSelected(null)} />;
  }

  const totalRows = datasets?.reduce((n, d) => n + (d.row_count || 0), 0) ?? 0;
  const totalBytes = datasets?.reduce((n, d) => n + d.file_size_bytes, 0) ?? 0;
  const outputs = datasets?.filter((d) => d.source_execution_id).length ?? 0;

  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-3">
        <Stat icon={Layers} label="Datasets" sub={datasets ? `${datasets.length - outputs} uploaded · ${outputs} from pipelines` : "Loading…"}>
          {datasets ? <AnimatedNumber value={datasets.length} /> : error ? "—" : <Skeleton className="mt-1 h-6 w-12" />}
        </Stat>
        <Stat icon={Workflow} label="Profiled records" sub="Rows across all datasets">
          {datasets ? <AnimatedNumber value={totalRows} /> : error ? "—" : <Skeleton className="mt-1 h-6 w-20" />}
        </Stat>
        <Stat icon={HardDrive} label="Storage" sub="Managed CSV files">
          {datasets ? formatBytes(totalBytes) : error ? "—" : <Skeleton className="mt-1 h-6 w-16" />}
        </Stat>
      </div>

      <div className="flex items-center justify-between gap-4">
        <h2 className="text-base font-semibold tracking-tight">Catalogue</h2>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={refresh} disabled={loading} title="Refresh datasets">
            <RefreshCw className={loading ? "size-3.5 animate-spin" : "size-3.5"} aria-hidden />
            <span className="hidden sm:inline">Refresh</span>
          </Button>
          <Button size="sm" onClick={() => setShowUpload(!showUpload)} variant={showUpload ? "outline" : "default"}>
            {showUpload ? <X className="size-3.5" aria-hidden /> : <Plus className="size-3.5" aria-hidden />}
            {showUpload ? "Close" : "Upload CSV"}
          </Button>
        </div>
      </div>

      {showUpload ? (
        <div className="animate-fade-up">
          <DatasetUpload onSuccess={handleUploadSuccess} />
        </div>
      ) : null}

      {error ? (
        <div className="border-destructive/20 bg-destructive/5 text-destructive flex items-center justify-between rounded-xl border p-4 text-sm">
          <span className="flex items-center gap-2">
            <AlertCircle className="size-4 shrink-0" aria-hidden />
            {error}
          </span>
          <Button variant="outline" size="sm" onClick={refresh}>
            Retry
          </Button>
        </div>
      ) : null}

      {datasets === null ? (
        error ? null : (
          <div className="space-y-2">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-14 w-full rounded-lg" />
            ))}
            <span className="sr-only">Loading datasets…</span>
          </div>
        )
      ) : (
        <DatasetList datasets={datasets} onSelectDataset={setSelected} />
      )}
    </div>
  );
}
