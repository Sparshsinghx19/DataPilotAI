import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AssistantAnswer } from "@/components/knowledge/assistant-answer";
import { CitationSheet } from "@/components/knowledge/citation-sheet";
import type { Citation } from "@/lib/api/knowledge-types";

const citations: Citation[] = [
  {
    source_id: "S1",
    document_id: "doc-a",
    document_name: "Engineering Handbook",
    original_filename: "handbook.pdf",
    chunk_id: "chunk-1",
    chunk_index: 3,
    page_number: 12,
    section: "Naming › Tables",
    excerpt: "Staging tables use the stg_ prefix.\n  Indented line kept.",
    similarity: 0.8123,
  },
  {
    source_id: "S2",
    document_id: "doc-b",
    document_name: "Runbook",
    original_filename: "runbook.md",
    chunk_id: "chunk-2",
    chunk_index: 0,
    page_number: null,
    section: null,
    excerpt: "Retry the load once.",
    similarity: 0.7,
  },
];

const answer = "Staging tables use stg_ [S1].\n\nRetry once [S2] and see [S5].";

function Harness() {
  const [active, setActive] = useState<Citation | null>(null);
  return (
    <>
      <AssistantAnswer content={answer} status="answered" citations={citations} onOpenCitation={setActive} />
      <CitationSheet citation={active} onOpenChange={(open) => !open && setActive(null)} />
    </>
  );
}

describe("AssistantAnswer", () => {
  it("renders markers as buttons only for known source ids", () => {
    render(<AssistantAnswer content={answer} status="answered" citations={citations} onOpenCitation={vi.fn()} />);

    // Inline marker + the sources list entry share the accessible label.
    expect(screen.getAllByRole("button", { name: "Source S1: Engineering Handbook, page 12" })).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: "Source S2: Runbook" })).toHaveLength(2);
    expect(screen.queryByRole("button", { name: /S5/ })).toBeNull();
    expect(screen.getByText(/and see \[S5\]\./)).toBeTruthy();
    // Paragraphs are split on blank lines.
    expect(screen.getByText(/Staging tables use stg_/).closest("p")).not.toBe(
      screen.getByText(/Retry once/).closest("p"),
    );
  });

  it("styles insufficient-context answers as informational", () => {
    render(
      <AssistantAnswer
        content="The documents do not cover this."
        status="insufficient_context"
        citations={[]}
        onOpenCitation={vi.fn()}
      />,
    );
    expect(screen.getByText("Not enough information in the indexed documents")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("opens the citation panel with the excerpt when a marker is clicked", async () => {
    const user = userEvent.setup();
    render(<Harness />);

    const [inlineMarker] = screen.getAllByRole("button", { name: "Source S1: Engineering Handbook, page 12" });
    await user.click(inlineMarker);

    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("handbook.pdf");
    expect(dialog.textContent).toContain("Naming › Tables");
    expect(dialog.textContent).toContain("0.812");
    const excerpt = screen.getByTestId("citation-excerpt");
    expect(excerpt.textContent).toBe("Staging tables use the stg_ prefix.\n  Indented line kept.");
  });
});
