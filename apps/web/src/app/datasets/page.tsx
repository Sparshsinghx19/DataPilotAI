"use client";

import { useEffect, useState } from "react";
import { AlertCircle, Database, HardDrive, Layers, Plus, RefreshCw, X } from "lucide-react";

import { PageHeader } from "@/components/common/page-header";
import { DatasetDetail } from "@/components/datasets/dataset-detail";
import { DatasetList } from "@/components/datasets/dataset-list";
import { DatasetUpload } from "@/components/datasets/dataset-upload";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/api/client";
import { listDatasets } from "@/lib/api/datasets";
import type { Dataset } from "@/lib/api/types";
import { formatBytes, formatNumber } from "@/lib/formatters";

export default function DatasetsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [selectedDataset, setSelectedDataset] = useState<Dataset | null>(null);
  const [showUpload, setShowUpload] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // True once the list has loaded successfully; until then totals are unknown, not zero.
  const [hasLoaded, setHasLoaded] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let mounted = true;
    const controller = new AbortController();

    async function load() {
      setLoading(true);
      setError(null);
      try {
        const response = await listDatasets({ limit: 100 }, controller.signal);
        if (mounted) {
          setDatasets(response.items);
          setHasLoaded(true);
          // Deep link from an execution's "Saved as dataset" (M6): /datasets?dataset=<id>
          const wanted = new URLSearchParams(window.location.search).get("dataset");
          const match = wanted ? response.items.find((d) => d.id === wanted) : undefined;
          if (match) setSelectedDataset(match);
        }
      } catch (err) {
        if (!controller.signal.aborted && mounted) {
          setError(
            err instanceof ApiError ? err.message : "Unable to load datasets from the API.",
          );
        }
      } finally {
        if (mounted) setLoading(false);
      }
    }

    load();
    return () => {
      mounted = false;
      controller.abort();
    };
  }, [refreshKey]);

  const handleUploadSuccess = (newDataset: Dataset) => {
    setShowUpload(false);
    setDatasets((prev) => [newDataset, ...prev.filter((d) => d.id !== newDataset.id)]);
    setSelectedDataset(newDataset);
  };

  const totalRows = datasets.reduce((acc, d) => acc + (d.row_count || 0), 0);
  const totalBytes = datasets.reduce((acc, d) => acc + d.file_size_bytes, 0);
  const metricsKnown = hasLoaded || datasets.length > 0;
  const unknownMetric = loading ? "…" : "—";

  return (
    <>
      <PageHeader
        title="Dataset Management"
        description="Ingest and profile structured tabular datasets, inspect schema inferences, and validate data quality."
        meta={
          <Badge variant="outline" className="text-xs">
            Available
          </Badge>
        }
      />

      {selectedDataset ? (
        <DatasetDetail
          dataset={selectedDataset}
          onBack={() => setSelectedDataset(null)}
        />
      ) : (
        <div className="space-y-6">
          {/* Summary Metric Cards */}
          <div className="grid gap-4 sm:grid-cols-3">
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs font-medium text-muted-foreground flex items-center justify-between">
                  <span>Registered Datasets</span>
                  <Database className="size-4 text-muted-foreground" aria-hidden />
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">{metricsKnown ? formatNumber(datasets.length) : unknownMetric}</div>
                <p className="text-xs text-muted-foreground mt-1">Available for pipelines</p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs font-medium text-muted-foreground flex items-center justify-between">
                  <span>Total Profiled Records</span>
                  <Layers className="size-4 text-muted-foreground" aria-hidden />
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">{metricsKnown ? formatNumber(totalRows) : unknownMetric}</div>
                <p className="text-xs text-muted-foreground mt-1">Rows across all datasets</p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs font-medium text-muted-foreground flex items-center justify-between">
                  <span>Storage Volume</span>
                  <HardDrive className="size-4 text-muted-foreground" aria-hidden />
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold">{metricsKnown ? formatBytes(totalBytes) : unknownMetric}</div>
                <p className="text-xs text-muted-foreground mt-1">Managed CSV files</p>
              </CardContent>
            </Card>
          </div>

          {/* Action Bar */}
          <div className="flex items-center justify-between gap-4">
            <h2 className="text-base font-semibold">Registered Datasets</h2>
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setRefreshKey((k) => k + 1)}
                disabled={loading}
                className="h-8 gap-1.5 cursor-pointer"
                title="Refresh datasets"
              >
                <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} />
                <span className="hidden sm:inline">Refresh</span>
              </Button>
              <Button
                size="sm"
                onClick={() => setShowUpload(!showUpload)}
                className="h-8 gap-1.5 cursor-pointer"
              >
                {showUpload ? (
                  <>
                    <X className="size-3.5" />
                    <span>Close</span>
                  </>
                ) : (
                  <>
                    <Plus className="size-3.5" />
                    <span>Upload CSV</span>
                  </>
                )}
              </Button>
            </div>
          </div>

          {/* Collapsible Upload Panel */}
          {showUpload && (
            <div className="animate-in fade-in-50 duration-200">
              <DatasetUpload onSuccess={handleUploadSuccess} />
            </div>
          )}

          {/* Error Banner */}
          {error && (
            <div className="flex items-center justify-between rounded-lg border border-destructive/20 bg-destructive/5 p-4 text-xs text-destructive">
              <div className="flex items-center gap-2">
                <AlertCircle className="size-4 shrink-0" />
                <span>{error}</span>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setRefreshKey((k) => k + 1)}
                className="h-7 text-xs"
              >
                Retry
              </Button>
            </div>
          )}

          {/* Dataset Table or Loading Skeleton */}
          {loading && datasets.length === 0 ? (
            <div className="rounded-xl border border-border p-12 text-center text-sm text-muted-foreground flex flex-col items-center justify-center gap-2">
              <RefreshCw className="size-5 animate-spin text-primary" />
              <span>Loading datasets from DataPilot API…</span>
            </div>
          ) : error && !metricsKnown ? null : (
            <DatasetList
              datasets={datasets}
              onSelectDataset={(d) => setSelectedDataset(d)}
            />
          )}
        </div>
      )}
    </>
  );
}
