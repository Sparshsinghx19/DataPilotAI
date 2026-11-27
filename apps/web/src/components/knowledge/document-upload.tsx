"use client";

import { useId, useRef, useState } from "react";
import { CheckCircle2, Loader2, UploadCloud } from "lucide-react";

import { ErrorNotice } from "@/components/knowledge/error-notice";
import { ApiError } from "@/lib/api/client";
import { uploadDocument } from "@/lib/api/knowledge";
import type { DocumentResponse, KnowledgeLimits } from "@/lib/api/knowledge-types";
import { formatBytes } from "@/lib/formatters";
import {
  acceptAttribute,
  DEFAULT_SUPPORTED_EXTENSIONS,
  validateUploadFile,
} from "@/lib/knowledge/upload-validation";
import { cn } from "@/lib/utils";

interface DocumentUploadProps {
  limits: KnowledgeLimits | null;
  documents: DocumentResponse[];
  onUploaded: (document: DocumentResponse) => void;
  onShowDocument: (id: string) => void;
}

type UploadState =
  | { kind: "idle" }
  | { kind: "uploading"; filename: string }
  | { kind: "success"; document: DocumentResponse }
  | { kind: "error"; error: unknown; duplicateOf: string | null };

/** Drag-and-drop / file-picker upload. One file at a time; processing continues server-side. */
export function DocumentUpload({ limits, documents, onUploaded, onShowDocument }: DocumentUploadProps) {
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);
  const [state, setState] = useState<UploadState>({ kind: "idle" });

  const extensions = limits?.supported_extensions.length
    ? limits.supported_extensions
    : DEFAULT_SUPPORTED_EXTENSIONS;
  const maxBytes = limits?.max_upload_bytes ?? null;
  const uploading = state.kind === "uploading";

  async function handleFile(file: File) {
    if (uploading) return;
    const check = validateUploadFile(file, { maxUploadBytes: maxBytes, supportedExtensions: extensions });
    if (!check.ok) {
      setState({ kind: "error", error: check.message, duplicateOf: null });
      return;
    }
    setState({ kind: "uploading", filename: file.name });
    try {
      const document = await uploadDocument(file);
      setState({ kind: "success", document });
      onUploaded(document);
    } catch (err) {
      const duplicateOf =
        err instanceof ApiError && err.code === "document_duplicate"
          ? (err.details.find((detail) => detail.field === "document_id")?.message ?? null)
          : null;
      setState({ kind: "error", error: err, duplicateOf });
    } finally {
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  const duplicate =
    state.kind === "error" && state.duplicateOf
      ? (documents.find((document) => document.id === state.duplicateOf) ?? null)
      : null;

  return (
    <div className="space-y-2">
      <label
        htmlFor={inputId}
        onDragOver={(event) => {
          event.preventDefault();
          if (!uploading) setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragOver(false);
          const file = event.dataTransfer.files?.[0];
          if (file) void handleFile(file);
        }}
        className={cn(
          "flex cursor-pointer flex-col items-center justify-center gap-1 rounded-lg border-2 border-dashed px-4 py-5 text-center transition-colors has-[:focus-visible]:border-ring has-[:focus-visible]:ring-3 has-[:focus-visible]:ring-ring/50",
          dragOver ? "border-primary bg-primary/5" : "border-border hover:border-primary/50 hover:bg-muted/30",
          uploading && "cursor-wait opacity-70",
        )}
      >
        <input
          ref={inputRef}
          id={inputId}
          type="file"
          accept={acceptAttribute(extensions)}
          className="sr-only"
          disabled={uploading}
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void handleFile(file);
          }}
        />
        {uploading ? (
          <Loader2 className="size-6 animate-spin text-primary motion-reduce:animate-none" aria-hidden />
        ) : (
          <UploadCloud className="size-6 text-muted-foreground" aria-hidden />
        )}
        <span className="text-sm font-medium">
          {uploading ? `Uploading ${state.filename}…` : "Drop a document or click to browse"}
        </span>
        <span className="text-xs text-muted-foreground">
          {extensions.map((ext) => `.${ext.replace(/^\./, "")}`).join(", ")}
          {maxBytes !== null ? ` · up to ${formatBytes(maxBytes)}` : ""}
        </span>
      </label>

      <div aria-live="polite">
        {state.kind === "success" ? (
          <p className="flex items-start gap-2 rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-2.5 text-xs text-emerald-700 dark:text-emerald-400">
            <CheckCircle2 className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span className="break-words">
              “{state.document.name}” uploaded. Text extraction and indexing continue in the
              background.
            </span>
          </p>
        ) : null}
        {state.kind === "error" ? (
          <ErrorNotice error={state.error} fallback="The upload failed.">
            {state.duplicateOf ? (
              <p className="text-foreground">
                Existing document:{" "}
                {duplicate ? (
                  <button
                    type="button"
                    className="font-medium underline underline-offset-2"
                    onClick={() => onShowDocument(duplicate.id)}
                  >
                    {duplicate.name}
                  </button>
                ) : (
                  <span className="font-mono break-all">{state.duplicateOf}</span>
                )}
              </p>
            ) : null}
          </ErrorNotice>
        ) : null}
      </div>
    </div>
  );
}
