import type { Citation } from "@/lib/api/knowledge-types";

export type AnswerSegment =
  | { type: "text"; text: string }
  | { type: "citation"; sourceId: string; citation: Citation };

/** Matches `[S1]` and grouped forms such as `[S1, S2]` / `[S1,S2]`. */
const MARKER_GROUP = /\[\s*(S\d+(?:\s*,\s*S\d+)*)\s*\]/g;

function pushText(segments: AnswerSegment[], text: string): void {
  if (!text) return;
  const last = segments[segments.length - 1];
  if (last && last.type === "text") {
    last.text += text;
  } else {
    segments.push({ type: "text", text });
  }
}

/**
 * Splits answer text into plain text and citation markers. Only ids present in `citations`
 * (resolved server-side) become citation segments; unknown ids stay as plain text so the UI
 * never links to a source that does not exist.
 */
export function parseCitationMarkers(text: string, citations: readonly Citation[]): AnswerSegment[] {
  const byId = new Map(citations.map((citation) => [citation.source_id, citation]));
  const segments: AnswerSegment[] = [];
  let cursor = 0;

  for (const match of text.matchAll(MARKER_GROUP)) {
    const start = match.index ?? 0;
    pushText(segments, text.slice(cursor, start));
    cursor = start + match[0].length;

    const ids = match[1].split(",").map((id) => id.trim());
    if (!ids.some((id) => byId.has(id))) {
      pushText(segments, match[0]);
      continue;
    }
    for (const id of ids) {
      const citation = byId.get(id);
      if (citation) {
        segments.push({ type: "citation", sourceId: id, citation });
      } else {
        pushText(segments, `[${id}]`);
      }
    }
  }
  pushText(segments, text.slice(cursor));
  return segments;
}

/** Splits plain text into paragraphs on blank lines; single line breaks are kept inside. */
export function splitParagraphs(text: string): string[] {
  return text
    .replace(/\r\n?/g, "\n")
    .split(/\n(?:[ \t]*\n)+/)
    .map((paragraph) => paragraph.replace(/^\n+|\n+$/g, ""))
    .filter((paragraph) => paragraph.trim().length > 0);
}

export interface CitedDocumentGroup {
  documentId: string;
  documentName: string;
  originalFilename: string;
  colorIndex: number;
  citations: Citation[];
}

/** Groups citations by document, in order of first appearance. */
export function groupCitationsByDocument(citations: readonly Citation[]): CitedDocumentGroup[] {
  const groups = new Map<string, CitedDocumentGroup>();
  for (const citation of citations) {
    let group = groups.get(citation.document_id);
    if (!group) {
      group = {
        documentId: citation.document_id,
        documentName: citation.document_name,
        originalFilename: citation.original_filename,
        colorIndex: groups.size,
        citations: [],
      };
      groups.set(citation.document_id, group);
    }
    group.citations.push(citation);
  }
  return [...groups.values()];
}

/** Accessible label for a citation marker, e.g. "Source S1: Handbook, page 3". */
export function citationLabel(citation: Citation): string {
  const page = citation.page_number !== null ? `, page ${citation.page_number}` : "";
  return `Source ${citation.source_id}: ${citation.document_name}${page}`;
}
