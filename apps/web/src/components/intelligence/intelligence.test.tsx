import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DatasetIntelligence } from "@/components/intelligence/dataset-intelligence";
import { ClarificationForm } from "@/components/pipelines/clarification-form";
import type { IntelligenceResponse, Recommendation } from "@/lib/api/intelligence";
import type { ClarificationQuestion } from "@/lib/api/pipelines";

const api = vi.hoisted(() => ({ revisePipeline: vi.fn(), getDatasetIntelligence: vi.fn() }));
vi.mock("@/lib/api/pipelines", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/pipelines")>()),
  revisePipeline: api.revisePipeline,
}));
vi.mock("@/lib/api/intelligence", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/intelligence")>()),
  getDatasetIntelligence: api.getDatasetIntelligence,
}));
vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href}>{children}</a>,
}));
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;

const DROP: Recommendation = {
  id: "rec_drop_region_and_sales_rep",
  kind: "transformation",
  title: "Remove the derived column Region_and_Sales_Rep",
  finding_ids: ["derived:Region_and_Sales_Rep"],
  columns: ["Region_and_Sales_Rep"],
  discovered: "Region_and_Sales_Rep is derivable from Region and Sales_Rep.",
  why: "It duplicates information already in Region and Sales_Rep.",
  evidence: ["rows rebuilt exactly: 1000", "rows compared: 1000"],
  action: "Drop Region_and_Sales_Rep (final select_columns).",
  impact: "One fewer column; every value stays recoverable from its parts.",
  information_loss: null,
  requires_approval: true,
  consequences: ["drop_column"],
  supported: true,
  unsupported_reason: null,
  priority: 2,
  relevance: "high",
  basis: "record_verified",
  confidence: "high",
  limitations: [],
  schema_change: { removed: ["Region_and_Sales_Rep"] },
  options: [
    { value: "accept", label: "Remove Region_and_Sales_Rep", effect: { steps: [], drop_columns: ["Region_and_Sales_Rep"] } },
    { value: "reject", label: "Keep Region_and_Sales_Rep", description: "Nothing changes." },
  ],
};

function question(rec: Recommendation): ClarificationQuestion {
  return {
    id: rec.id,
    question: `${rec.title}?`,
    kind: "single",
    options: rec.options,
    suggested: rec.requires_approval ? [] : ["accept"],
    allow_custom: true,
    reason: rec.why,
    source: "intelligence",
    recommendation: rec,
    fingerprint: "f",
  };
}

describe("recommendation decisions in the clarification form", () => {
  beforeEach(() => {
    api.revisePipeline.mockReset().mockResolvedValue({ pipeline: {}, version: {} });
  });

  it("starts consequential recommendations undecided and submits only explicit choices", async () => {
    const trim: Recommendation = {
      ...DROP,
      id: "rec_trim_text",
      title: "Trim whitespace",
      requires_approval: false,
      consequences: [],
      schema_change: {},
      options: [
        { value: "accept", label: "Trim whitespace", effect: { steps: [], drop_columns: [] } },
        { value: "reject", label: "Keep as is" },
      ],
    };
    render(
      <ClarificationForm
        pipelineId="p-1"
        baseVersion={1}
        questions={[question(DROP), question(trim)]}
        usePolicies={false}
        editable
        onAnswered={() => {}}
        intelligence={{
          available: true,
          evidence: "records",
          rows_analyzed: 1000,
          sampled: false,
          complete: true,
          recommendations: [
            { id: "rec_arith", title: "Validate Sales_Amount = Quantity_Sold * Unit_Price", kind: "transformation", supported: false, unsupported_reason: "Cross-column expressions are not allowlisted.", requires_approval: false, priority: 3, basis: "record_verified", confidence: "high" },
          ],
        }}
      />,
    );
    const user = userEvent.setup();
    const decide = screen.getAllByRole("radio", { name: /Decide later/ });
    expect((decide[0] as HTMLInputElement).checked).toBe(true); // consequential: nothing preselected
    expect((screen.getByRole("radio", { name: /Remove Region_and_Sales_Rep/ }) as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/Validate Sales_Amount/)).toBeTruthy(); // unsupported disclosed
    expect(screen.getByText("Needs your approval")).toBeTruthy();

    await user.click(screen.getAllByRole("button", { name: /Inspect evidence/ })[0]);
    expect(screen.getByText("rows rebuilt exactly: 1000")).toBeTruthy();

    await user.click(screen.getByRole("radio", { name: /Remove Region_and_Sales_Rep/ }));
    expect(screen.getByText(/Columns removed from the output: Region_and_Sales_Rep/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: /Continue planning/ }));
    await waitFor(() => expect(api.revisePipeline).toHaveBeenCalled());
    const body = api.revisePipeline.mock.calls[0][1];
    expect(body.answers).toEqual([
      { question_id: DROP.id, values: ["accept"], custom: null },
      { question_id: "rec_trim_text", values: ["accept"], custom: null },
    ]);
  });
});

const RESPONSE: IntelligenceResponse = {
  objective: "general_cleaning",
  objective_source: "explicit",
  target_column: null,
  cached: false,
  recommendations: [DROP, { ...DROP, id: "rec_case_status", title: "Normalise letter case in status", supported: false, unsupported_reason: "No case operation.", options: [] }],
  report: {
    analysis_version: "1.0.0",
    source_kind: "dataset",
    source_name: "sales_data",
    rows_total: 1000,
    rows_analyzed: 500,
    sampled: true,
    sampling: "500 evenly spaced rows of 1000",
    complete: false,
    incomplete: ["correlation: time budget of 10s reached"],
    budget: {},
    resources: { duration_ms: 120 },
    completeness_pct: 100,
    columns: [],
    findings: [
      {
        id: "derived:Region_and_Sales_Rep",
        kind: "derived_composite",
        title: "Region_and_Sales_Rep is derivable from Region and Sales_Rep",
        columns: ["Region_and_Sales_Rep"],
        related: ["Region", "Sales_Rep"],
        basis: "record_verified",
        severity: "medium",
        confidence: "medium",
        evidence: [{ label: "rows compared", value: 500 }],
        coverage: { method: "systematic_sample", rows_total: 1000, rows_analyzed: 500, sampled: true },
        limitations: ["Checked on 500 of 1000 rows; not verified for the remaining rows."],
        suggested_action: "Drop Region_and_Sales_Rep.",
      },
    ],
  },
};

describe("dataset intelligence panel", () => {
  it("shows findings with their basis, sampling and partial-analysis state", async () => {
    api.getDatasetIntelligence.mockReset().mockResolvedValue(RESPONSE);
    render(<DatasetIntelligence datasetId="d-1" />);
    expect((await screen.findAllByText(/Region_and_Sales_Rep is derivable/)).length).toBeGreaterThan(0);
    expect(screen.getByText(/Partial analysis: correlation/)).toBeTruthy();
    expect(screen.getByText(/500 evenly spaced rows/)).toBeTruthy();
    expect(screen.getAllByText(/Checked against records/).length).toBeGreaterThan(0);
    expect(screen.getByText(/Not expressible as pipeline operations/)).toBeTruthy();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Business objective"), "ml_features");
    await waitFor(() => expect(api.getDatasetIntelligence).toHaveBeenLastCalledWith("d-1", "ml_features", expect.anything()));
  });

  it("reports a failed analysis", async () => {
    api.getDatasetIntelligence.mockReset().mockRejectedValue(new Error("boom"));
    render(<DatasetIntelligence datasetId="d-1" />);
    expect((await screen.findByRole("alert")).textContent).toContain("Analysis unavailable");
  });
});
