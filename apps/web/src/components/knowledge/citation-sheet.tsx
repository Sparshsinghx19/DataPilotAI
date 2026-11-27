"use client";

import { FileText } from "lucide-react";

import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import type { Citation } from "@/lib/api/knowledge-types";

interface CitationSheetProps {
  citation: Citation | null;
  onOpenChange: (open: boolean) => void;
}

function DetailRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[7rem_minmax(0,1fr)] gap-2 py-1.5 text-xs">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="break-words text-foreground">{children}</dd>
    </div>
  );
}

/** Side panel showing the server-resolved source behind a citation marker. */
export function CitationSheet({ citation, onOpenChange }: CitationSheetProps) {
  return (
    <Sheet open={citation !== null} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full gap-0 sm:max-w-md">
        {citation ? (
          <>
            <SheetHeader className="border-b">
              <SheetTitle className="flex items-center gap-2">
                <FileText className="size-4 text-muted-foreground" aria-hidden />
                <span>Source {citation.source_id}</span>
              </SheetTitle>
              <SheetDescription className="break-words">{citation.document_name}</SheetDescription>
            </SheetHeader>
            <div className="flex-1 overflow-y-auto p-4">
              <dl className="divide-y divide-border/60">
                <DetailRow label="Document">{citation.document_name}</DetailRow>
                <DetailRow label="File">
                  <span className="font-mono">{citation.original_filename}</span>
                </DetailRow>
                {citation.page_number !== null ? (
                  <DetailRow label="Page">{citation.page_number}</DetailRow>
                ) : null}
                {citation.section ? <DetailRow label="Section">{citation.section}</DetailRow> : null}
                <DetailRow label="Chunk">#{citation.chunk_index}</DetailRow>
                <DetailRow label="Similarity">
                  <span className="tabular-nums">{citation.similarity.toFixed(3)}</span>
                </DetailRow>
              </dl>
              <h3 className="mt-5 mb-2 text-xs font-medium text-muted-foreground">Excerpt</h3>
              <blockquote
                className="rounded-md border bg-muted/40 p-3 text-sm leading-relaxed whitespace-pre-wrap break-words"
                data-testid="citation-excerpt"
              >
                {citation.excerpt}
              </blockquote>
            </div>
          </>
        ) : null}
      </SheetContent>
    </Sheet>
  );
}
