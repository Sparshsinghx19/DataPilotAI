"use client";

import Link from "next/link";
import { Info, Search } from "lucide-react";

import { citationColorClass } from "@/components/knowledge/citation-colors";
import type { AnswerStatus, Citation } from "@/lib/api/knowledge-types";
import {
  citationLabel,
  groupCitationsByDocument,
  parseCitationMarkers,
  splitParagraphs,
} from "@/lib/knowledge/citations";
import { cn } from "@/lib/utils";

interface AssistantAnswerProps {
  content: string;
  status: AnswerStatus | null;
  citations: Citation[];
  onOpenCitation: (citation: Citation) => void;
}

/**
 * Renders an assistant answer as plain text (no HTML/markdown rendering). `[S1]`-style markers
 * become buttons only when the id is in this message's server-resolved citations.
 */
export function AssistantAnswer({ content, status, citations, onOpenCitation }: AssistantAnswerProps) {
  const groups = groupCitationsByDocument(citations);
  const colorByDocument = new Map(groups.map((group) => [group.documentId, group.colorIndex]));
  const paragraphs = splitParagraphs(content);
  const insufficient = status === "insufficient_context";

  return (
    <div
      className={cn(
        "space-y-3 rounded-xl border px-4 py-3 text-sm leading-relaxed",
        insufficient
          ? "border-primary/30 bg-primary/5 text-foreground"
          : "border-border bg-card text-card-foreground",
      )}
    >
      {insufficient ? (
        <p className="flex items-center gap-1.5 text-xs font-medium text-primary dark:text-primary">
          <Info className="size-3.5" aria-hidden />
          Not enough information in the indexed documents
        </p>
      ) : null}
      {status === "retrieval_only" ? (
        <p className="text-muted-foreground flex flex-wrap items-center gap-1.5 text-xs font-medium">
          <Search className="size-3.5" aria-hidden />
          Matching passages, no AI model used.
          <Link href="/account" className="text-foreground underline-offset-4 hover:underline">
            AI answers can be turned on in Account
          </Link>
        </p>
      ) : null}

      {paragraphs.map((paragraph, index) => (
        <p key={index} className="break-words whitespace-pre-wrap">
          {parseCitationMarkers(paragraph, citations).map((segment, segmentIndex) =>
            segment.type === "text" ? (
              <span key={segmentIndex}>{segment.text}</span>
            ) : (
              <button
                key={segmentIndex}
                type="button"
                onClick={() => onOpenCitation(segment.citation)}
                aria-label={citationLabel(segment.citation)}
                title={citationLabel(segment.citation)}
                className={cn(
                  "mx-0.5 inline-flex h-4.5 items-center rounded border px-1 align-baseline font-mono text-[10px] leading-none font-semibold outline-none hover:brightness-95 focus-visible:ring-3 focus-visible:ring-ring/50",
                  citationColorClass(colorByDocument.get(segment.citation.document_id) ?? 0),
                )}
              >
                {segment.sourceId}
              </button>
            ),
          )}
        </p>
      ))}

      {groups.length > 0 ? (
        <div className="border-t pt-2.5">
          <p className="mb-1.5 text-[11px] font-medium text-muted-foreground">Sources</p>
          <ul className="space-y-1.5">
            {groups.map((group) => (
              <li key={group.documentId} className="flex flex-wrap items-center gap-1.5 text-xs">
                <span
                  className={cn("size-2 shrink-0 rounded-full border", citationColorClass(group.colorIndex))}
                  aria-hidden
                />
                <span className="font-medium break-all">{group.documentName}</span>
                <span className="flex flex-wrap gap-1">
                  {group.citations.map((citation) => (
                    <button
                      key={citation.source_id}
                      type="button"
                      onClick={() => onOpenCitation(citation)}
                      aria-label={citationLabel(citation)}
                      className={cn(
                        "rounded border px-1.5 py-0.5 font-mono text-[10px] outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                        citationColorClass(group.colorIndex),
                      )}
                    >
                      {citation.source_id}
                      {citation.page_number !== null ? ` · p.${citation.page_number}` : ""}
                    </button>
                  ))}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
