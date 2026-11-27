"use client";

import { useState } from "react";
import { FileText, RotateCw, Trash2 } from "lucide-react";

import { ConfirmDialog } from "@/components/knowledge/confirm-dialog";
import { DocumentStatusBadge } from "@/components/knowledge/document-status-badge";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { deleteDocument, reindexDocument } from "@/lib/api/knowledge";
import type { DocumentResponse } from "@/lib/api/knowledge-types";
import { formatBytes, formatDate, formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

/** Server limit on document_ids per query. */
export const MAX_SCOPED_DOCUMENTS = 50;

interface DocumentListProps {
  documents: DocumentResponse[];
  total: number;
  highlightedId: string | null;
  selectedIds: string[];
  onSelectedIdsChange: (ids: string[]) => void;
  onDocumentChanged: (document: DocumentResponse) => void;
  onDocumentDeleted: (id: string) => void;
}

interface ActionError {
  documentId: string;
  error: unknown;
}

export function DocumentList({
  documents,
  total,
  highlightedId,
  selectedIds,
  onSelectedIdsChange,
  onDocumentChanged,
  onDocumentDeleted,
}: DocumentListProps) {
  const [pendingDelete, setPendingDelete] = useState<DocumentResponse | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<ActionError | null>(null);

  async function runAction(document: DocumentResponse, action: "reindex" | "delete") {
    setBusyId(document.id);
    setActionError(null);
    try {
      if (action === "reindex") {
        onDocumentChanged(await reindexDocument(document.id));
      } else {
        await deleteDocument(document.id);
        onDocumentDeleted(document.id);
      }
    } catch (error) {
      setActionError({ documentId: document.id, error });
    } finally {
      setBusyId(null);
    }
  }

  function toggleSelected(id: string, checked: boolean) {
    onSelectedIdsChange(
      checked ? [...selectedIds, id].slice(0, MAX_SCOPED_DOCUMENTS) : selectedIds.filter((item) => item !== id),
    );
  }

  if (documents.length === 0) {
    return (
      <div className="rounded-lg border border-dashed p-6 text-center text-xs text-muted-foreground">
        <FileText className="mx-auto mb-2 size-5" aria-hidden />
        No documents yet. Upload PDF, Markdown, or text files to build the knowledge base.
      </div>
    );
  }

  return (
    <>
      <ul className="divide-y rounded-lg border bg-card" aria-label="Documents">
        {documents.map((document) => {
          const selectable = document.status === "indexed";
          const selected = selectedIds.includes(document.id);
          const busy = busyId === document.id || document.status === "deleting";
          const canReindex = document.status === "indexed" || document.status === "failed";
          const checkboxId = `doc-scope-${document.id}`;
          return (
            <li
              key={document.id}
              id={`document-${document.id}`}
              className={cn(
                "space-y-1.5 px-3 py-2.5 transition-colors",
                highlightedId === document.id && "bg-primary/5 ring-1 ring-primary/30 ring-inset",
              )}
            >
              <div className="flex items-start gap-2.5">
                <div className="pt-0.5">
                  <Checkbox
                    id={checkboxId}
                    checked={selected}
                    disabled={!selectable || (!selected && selectedIds.length >= MAX_SCOPED_DOCUMENTS)}
                    onCheckedChange={(checked) => toggleSelected(document.id, checked === true)}
                    aria-label={
                      selectable
                        ? `Limit questions to ${document.name}`
                        : `${document.name} cannot be selected until it is indexed`
                    }
                  />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="truncate text-sm font-medium" title={document.name}>
                      {document.name}
                    </span>
                    <DocumentStatusBadge status={document.status} />
                  </div>
                  <p className="truncate text-[11px] text-muted-foreground" title={document.original_filename}>
                    {document.original_filename}
                  </p>
                  <p className="text-[11px] text-muted-foreground tabular-nums">
                    {formatBytes(document.file_size_bytes)}
                    {document.page_count !== null ? ` · ${formatNumber(document.page_count)} pages` : ""}
                    {document.status === "indexed" ? ` · ${formatNumber(document.chunk_count)} chunks` : ""}
                    {` · ${formatDate(document.created_at)}`}
                  </p>
                </div>
                <div className="flex shrink-0 gap-0.5">
                  {canReindex ? (
                    <Button
                      variant="ghost"
                      size="icon-xs"
                      disabled={busy}
                      onClick={() => void runAction(document, "reindex")}
                      aria-label={`Re-index ${document.name}`}
                      title="Re-index"
                    >
                      <RotateCw aria-hidden />
                    </Button>
                  ) : null}
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    disabled={busy}
                    onClick={() => setPendingDelete(document)}
                    aria-label={`Delete ${document.name}`}
                    title="Delete"
                    className="hover:text-destructive"
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </div>
              </div>
              {document.status === "failed" ? (
                <p className="rounded-md bg-destructive/5 px-2 py-1.5 text-[11px] text-destructive">
                  {document.error_message ?? "Processing failed."}
                  {document.error_stage ? (
                    <span className="text-muted-foreground"> (stage: {document.error_stage})</span>
                  ) : null}
                </p>
              ) : null}
              {actionError?.documentId === document.id ? (
                <ErrorNotice error={actionError.error} fallback="The action failed." />
              ) : null}
            </li>
          );
        })}
      </ul>
      {total > documents.length ? (
        <p className="text-[11px] text-muted-foreground">
          Showing the {documents.length} most recent of {formatNumber(total)} documents.
        </p>
      ) : null}

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
        title="Delete document?"
        description={
          <>
            “{pendingDelete?.name}” and its indexed chunks will be removed. Answers can no longer
            cite it. This cannot be undone.
          </>
        }
        confirmLabel="Delete document"
        onConfirm={() => {
          if (pendingDelete) void runAction(pendingDelete, "delete");
          setPendingDelete(null);
        }}
      />
    </>
  );
}
