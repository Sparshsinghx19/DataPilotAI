"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowLeft, Check, Copy, Database, FileSpreadsheet, Loader2, Sparkles, Table2 } from "lucide-react";

import { DatasetIntelligence } from "@/components/intelligence/dataset-intelligence";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ApiError } from "@/lib/api/client";
import { getDatasetPreview, getDatasetQuality, getDatasetSchema } from "@/lib/api/datasets";
import type {
  Dataset,
  DatasetPreviewResponse,
  DatasetQualityResponse,
  DatasetSchemaResponse,
} from "@/lib/api/types";
import { formatBytes, formatDate, formatNumber } from "@/lib/formatters";

import { DatasetPreviewTable } from "./dataset-preview-table";
import { DatasetQualityView } from "./dataset-quality-view";
import { DatasetSchemaTable } from "./dataset-schema-table";

interface DatasetDetailProps {
  dataset: Dataset;
  onBack: () => void;
}

type TabType = "preview" | "schema" | "quality" | "intelligence";

export function DatasetDetail({ dataset, onBack }: DatasetDetailProps) {
  const [activeTab, setActiveTab] = useState<TabType>("preview");
  const [copied, setCopied] = useState(false);

  // Data states
  const [preview, setPreview] = useState<DatasetPreviewResponse | null>(null);
  const [schema, setSchema] = useState<DatasetSchemaResponse | null>(null);
  const [quality, setQuality] = useState<DatasetQualityResponse | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    const controller = new AbortController();

    async function fetchData() {
      setLoading(true);
      setError(null);
      try {
        const [prevData, schemaData, qualityData] = await Promise.all([
          getDatasetPreview(dataset.id, 50, controller.signal),
          getDatasetSchema(dataset.id, controller.signal),
          getDatasetQuality(dataset.id, controller.signal),
        ]);
        if (mounted) {
          setPreview(prevData);
          setSchema(schemaData);
          setQuality(qualityData);
        }
      } catch (err) {
        if (!controller.signal.aborted && mounted) {
          setError(err instanceof ApiError ? err.message : "Failed to load dataset details.");
        }
      } finally {
        if (mounted) setLoading(false);
      }
    }

    fetchData();
    return () => {
      mounted = false;
      controller.abort();
    };
  }, [dataset.id]);

  const copyId = () => {
    navigator.clipboard.writeText(dataset.id);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-3">
          <Button variant="outline" size="sm" onClick={onBack} className="h-8 gap-1.5 cursor-pointer">
            <ArrowLeft className="size-3.5" aria-hidden />
            <span>All Datasets</span>
          </Button>
          <div className="h-4 w-px bg-border" />
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="size-5 text-primary" aria-hidden />
            <h2 className="text-xl font-semibold tracking-tight">{dataset.name}</h2>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Badge
            variant="outline"
            className="font-mono text-xs text-muted-foreground flex items-center gap-1"
          >
            <span>ID: {dataset.id.slice(0, 8)}…</span>
            <button
              onClick={copyId}
              title="Copy Dataset UUID"
              className="hover:text-foreground ml-1 cursor-pointer"
            >
              {copied ? (
                <Check className="size-3 text-emerald-500" />
              ) : (
                <Copy className="size-3" />
              )}
            </button>
          </Badge>
          <Badge
            variant="outline"
            className="bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
          >
            Profiled
          </Badge>
        </div>
      </div>

      {/* Metadata Overview Card */}
      <Card>
        <CardContent className="pt-4">
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 text-xs">
            <div>
              <span className="text-muted-foreground block mb-0.5">Original File</span>
              <span className="font-medium text-foreground truncate block">
                {dataset.original_filename}
              </span>
              {dataset.source_execution_id ? (
                <Link
                  className="text-muted-foreground block truncate underline-offset-4 hover:underline"
                  title={dataset.source_execution_id}
                  href={`/operations?tab=executions&execution=${dataset.source_execution_id}`}
                >
                  Output of pipeline execution {dataset.source_execution_id.slice(0, 8)}
                </Link>
              ) : null}
            </div>
            <div>
              <span className="text-muted-foreground block mb-0.5">Dimensions</span>
              <span className="font-medium font-mono text-foreground">
                {formatNumber(dataset.row_count)} rows × {formatNumber(dataset.column_count)} cols
              </span>
            </div>
            <div>
              <span className="text-muted-foreground block mb-0.5">File Size</span>
              <span className="font-medium font-mono text-foreground">
                {formatBytes(dataset.file_size_bytes)}
              </span>
            </div>
            <div>
              <span className="text-muted-foreground block mb-0.5">Ingested At</span>
              <span className="font-medium text-foreground">{formatDate(dataset.created_at)}</span>
            </div>
          </div>
          <div className="mt-3 flex flex-wrap gap-4 border-t pt-3 text-xs">
            <Link className="underline-offset-4 hover:underline" href={`/operations?tab=lineage&kind=dataset&id=${dataset.id}`}>
              View lineage
            </Link>
            <Link className="underline-offset-4 hover:underline" href={`/operations?tab=executions&dataset_id=${dataset.id}`}>
              Runs that read this dataset
            </Link>
          </div>
        </CardContent>
      </Card>

      {/* Tabs */}
      <div className="border-b border-border">
        <div className="flex gap-4 overflow-x-auto">
          <button
            onClick={() => setActiveTab("preview")}
            className={`pb-2.5 text-sm font-medium border-b-2 transition-colors flex items-center gap-1.5 cursor-pointer ${
              activeTab === "preview"
                ? "border-primary text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground"
            }`}
          >
            <Table2 className="size-4" />
            <span>Sample Preview</span>
          </button>
          <button
            onClick={() => setActiveTab("schema")}
            className={`pb-2.5 text-sm font-medium border-b-2 transition-colors flex items-center gap-1.5 cursor-pointer ${
              activeTab === "schema"
                ? "border-primary text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground"
            }`}
          >
            <Database className="size-4" />
            <span>Inferred Schema</span>
          </button>
          <button
            onClick={() => setActiveTab("quality")}
            className={`pb-2.5 text-sm font-medium border-b-2 transition-colors flex items-center gap-1.5 cursor-pointer ${
              activeTab === "quality"
                ? "border-primary text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground"
            }`}
          >
            <Check className="size-4" />
            <span>Data Quality</span>
          </button>
          <button
            onClick={() => setActiveTab("intelligence")}
            className={`pb-2.5 text-sm font-medium border-b-2 transition-colors flex items-center gap-1.5 cursor-pointer ${
              activeTab === "intelligence"
                ? "border-primary text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground"
            }`}
          >
            <Sparkles className="size-4" />
            <span>Intelligence</span>
          </button>
        </div>
      </div>

      {/* Tab Contents */}
      {loading ? (
        <div className="flex flex-col items-center justify-center p-12 text-sm text-muted-foreground gap-2">
          <Loader2 className="size-5 animate-spin text-primary" />
          <span>Loading dataset profile & preview…</span>
        </div>
      ) : error ? (
        <div className="rounded-lg border border-destructive/20 bg-destructive/5 p-4 text-xs text-destructive">
          <p className="font-medium">Error loading dataset details</p>
          <p className="mt-1">{error}</p>
        </div>
      ) : (
        <div>
          {activeTab === "preview" && preview && <DatasetPreviewTable preview={preview} />}
          {activeTab === "schema" && schema && <DatasetSchemaTable columns={schema.columns} />}
          {activeTab === "quality" && quality && <DatasetQualityView quality={quality} />}
          {activeTab === "intelligence" && <DatasetIntelligence datasetId={dataset.id} />}
        </div>
      )}
    </div>
  );
}
