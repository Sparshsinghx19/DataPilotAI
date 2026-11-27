import { describe, expect, it } from "vitest";

import type { Citation } from "@/lib/api/knowledge-types";
import {
  citationLabel,
  groupCitationsByDocument,
  parseCitationMarkers,
  splitParagraphs,
} from "@/lib/knowledge/citations";

function citation(sourceId: string, documentId = "doc-1", page: number | null = 1): Citation {
  return {
    source_id: sourceId,
    document_id: documentId,
    document_name: `Document ${documentId}`,
    original_filename: `${documentId}.pdf`,
    chunk_id: `chunk-${sourceId}`,
    chunk_index: 0,
    page_number: page,
    section: null,
    excerpt: `Excerpt for ${sourceId}`,
    similarity: 0.8,
  };
}

function shape(text: string, citations: Citation[]) {
  return parseCitationMarkers(text, citations).map((segment) =>
    segment.type === "text" ? segment.text : `<${segment.sourceId}>`,
  );
}

describe("parseCitationMarkers", () => {
  it("returns plain text when there are no markers", () => {
    expect(shape("No sources here.", [citation("S1")])).toEqual(["No sources here."]);
  });

  it("turns a known marker into a citation segment", () => {
    const segments = parseCitationMarkers("Use snake_case [S1].", [citation("S1")]);
    expect(segments).toHaveLength(3);
    expect(segments[1]).toMatchObject({ type: "citation", sourceId: "S1" });
    expect(shape("Use snake_case [S1].", [citation("S1")])).toEqual(["Use snake_case ", "<S1>", "."]);
  });

  it("keeps unknown markers as plain text", () => {
    expect(shape("Claim [S9] here.", [citation("S1")])).toEqual(["Claim [S9] here."]);
  });

  it("handles adjacent markers", () => {
    expect(shape("A [S1][S2] B", [citation("S1"), citation("S2")])).toEqual([
      "A ",
      "<S1>",
      "<S2>",
      " B",
    ]);
  });

  it("splits grouped markers and keeps unknown ids in a group as text", () => {
    const citations = [citation("S1"), citation("S2")];
    expect(shape("X [S1, S2].", citations)).toEqual(["X ", "<S1>", "<S2>", "."]);
    expect(shape("X [S1,S2]", citations)).toEqual(["X ", "<S1>", "<S2>"]);
    expect(shape("X [S1, S7]", citations)).toEqual(["X ", "<S1>", "[S7]"]);
    expect(shape("X [S7, S8]", citations)).toEqual(["X [S7, S8]"]);
  });

  it("ignores bracketed text that is not a source marker", () => {
    expect(shape("See [docs] and [s1] and [S1a]", [citation("S1")])).toEqual([
      "See [docs] and [s1] and [S1a]",
    ]);
  });

  it("does not match S1 inside S10", () => {
    expect(shape("[S10]", [citation("S1")])).toEqual(["[S10]"]);
    expect(shape("[S10]", [citation("S10")])).toEqual(["<S10>"]);
  });
});

describe("splitParagraphs", () => {
  it("splits on blank lines and keeps single line breaks", () => {
    expect(splitParagraphs("First line\nsecond line\n\n- a\n- b\r\n\r\n\n  \nEnd")).toEqual([
      "First line\nsecond line",
      "- a\n- b",
      "End",
    ]);
  });
});

describe("groupCitationsByDocument", () => {
  it("groups by document in order of first appearance", () => {
    const groups = groupCitationsByDocument([
      citation("S1", "b"),
      citation("S2", "a"),
      citation("S3", "b"),
    ]);
    expect(groups.map((g) => [g.documentId, g.colorIndex, g.citations.map((c) => c.source_id)])).toEqual([
      ["b", 0, ["S1", "S3"]],
      ["a", 1, ["S2"]],
    ]);
  });
});

describe("citationLabel", () => {
  it("includes the page only when known", () => {
    expect(citationLabel(citation("S1", "x", 4))).toBe("Source S1: Document x, page 4");
    expect(citationLabel(citation("S2", "x", null))).toBe("Source S2: Document x");
  });
});
