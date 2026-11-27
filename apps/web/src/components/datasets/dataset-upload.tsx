"use client";

import { useRef, useState } from "react";
import { AlertCircle, CheckCircle2, FileUp, Loader2, UploadCloud } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { QuotaHint } from "@/components/account/quota-hint";
import { ApiError } from "@/lib/api/client";
import { uploadDataset } from "@/lib/api/datasets";
import type { Dataset } from "@/lib/api/types";
import { formatBytes } from "@/lib/formatters";
import { cn } from "@/lib/utils";

const MAX_SIZE_BYTES = 50 * 1024 * 1024; // 50MB

interface DatasetUploadProps {
  onSuccess: (dataset: Dataset) => void;
  className?: string;
}

export function DatasetUpload({ onSuccess, className }: DatasetUploadProps) {
  const [dragOver, setDragOver] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [customName, setCustomName] = useState("");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<ApiError | string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleFile = (file: File) => {
    setError(null);
    setSuccessMsg(null);
    if (!file.name.toLowerCase().endsWith(".csv")) {
      setError("Only CSV files (.csv) are supported.");
      setSelectedFile(null);
      return;
    }
    if (file.size > MAX_SIZE_BYTES) {
      setError(`File exceeds the 50MB maximum limit (${formatBytes(file.size)}).`);
      setSelectedFile(null);
      return;
    }
    setSelectedFile(file);
    if (!customName) {
      setCustomName(file.name.replace(/\.[^/.]+$/, ""));
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFile(e.dataTransfer.files[0]);
    }
  };

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedFile) return;

    setUploading(true);
    setError(null);
    setSuccessMsg(null);

    try {
      const dataset = await uploadDataset(selectedFile, customName);
      setSuccessMsg(`Dataset "${dataset.name}" registered and profiled successfully.`);
      setSelectedFile(null);
      setCustomName("");
      if (fileInputRef.current) fileInputRef.current.value = "";
      onSuccess(dataset);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err);
      } else {
        setError("An unexpected error occurred during upload.");
      }
    } finally {
      setUploading(false);
    }
  };

  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <UploadCloud className="size-5 text-primary" aria-hidden />
          <span>Upload CSV Dataset</span>
        </CardTitle>
        <CardDescription>
          Drag & drop a CSV file to ingest, profile columns, and compute automated quality metrics.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleUpload} className="space-y-4">
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            className={cn(
              "flex flex-col items-center justify-center rounded-xl border-2 border-dashed p-6 text-center transition-colors cursor-pointer",
              dragOver
                ? "border-primary bg-primary/5"
                : "border-border hover:border-primary/50 hover:bg-muted/30",
              selectedFile && "border-emerald-500/50 bg-emerald-500/5",
            )}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,text/csv"
              className="hidden"
              onChange={(e) => {
                if (e.target.files && e.target.files[0]) {
                  handleFile(e.target.files[0]);
                }
              }}
            />

            {selectedFile ? (
              <div className="flex flex-col items-center gap-1.5">
                <FileUp className="size-8 text-emerald-600 dark:text-emerald-400" aria-hidden />
                <p className="font-medium text-foreground">{selectedFile.name}</p>
                <p className="text-xs text-muted-foreground">{formatBytes(selectedFile.size)}</p>
                <span className="text-xs text-primary underline mt-1">Change selected file</span>
              </div>
            ) : (
              <div className="flex flex-col items-center gap-1.5">
                <UploadCloud className="size-8 text-muted-foreground" aria-hidden />
                <p className="text-sm font-medium">Click or drag a CSV file here</p>
                <p className="text-xs text-muted-foreground">Up to 50MB · UTF-8 or Latin-1</p>
              </div>
            )}
          </div>

          {selectedFile && (
            <div className="space-y-1.5">
              <label htmlFor="custom-name" className="text-xs font-medium text-muted-foreground">
                Dataset Name (Optional)
              </label>
              <input
                id="custom-name"
                type="text"
                value={customName}
                onChange={(e) => setCustomName(e.target.value)}
                placeholder={selectedFile.name.replace(/\.[^/.]+$/, "")}
                className="w-full rounded-md border border-input bg-background px-3 py-1.5 text-sm outline-none focus:border-ring focus:ring-1 focus:ring-ring"
                disabled={uploading}
              />
            </div>
          )}

          {error && (
            <div className="flex items-start gap-2.5 rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-sm text-destructive">
              <AlertCircle className="size-4 shrink-0 mt-0.5" aria-hidden />
              <div className="flex-1 text-xs">
                <p className="font-medium">
                  {typeof error === "string" ? error : error.message}
                </p>
                <QuotaHint error={error} />
                {typeof error !== "string" && error.requestId && (
                  <p className="mt-1 text-muted-foreground font-mono">
                    Request ID: {error.requestId}
                  </p>
                )}
              </div>
            </div>
          )}

          {successMsg && (
            <div className="flex items-center gap-2.5 rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3 text-xs text-emerald-600 dark:text-emerald-400">
              <CheckCircle2 className="size-4 shrink-0" aria-hidden />
              <span>{successMsg}</span>
            </div>
          )}

          <div className="flex justify-end gap-2">
            {selectedFile && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setSelectedFile(null);
                  setCustomName("");
                  setError(null);
                  if (fileInputRef.current) fileInputRef.current.value = "";
                }}
                disabled={uploading}
              >
                Clear
              </Button>
            )}
            <Button type="submit" size="sm" disabled={!selectedFile || uploading}>
              {uploading ? (
                <>
                  <Loader2 className="size-3.5 animate-spin mr-1.5" aria-hidden />
                  Uploading & Profiling…
                </>
              ) : (
                "Upload and Ingest"
              )}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
