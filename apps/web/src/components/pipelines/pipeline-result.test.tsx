import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { citationsByStep, describeStep, PipelineResult } from "@/components/pipelines/pipeline-result";
import type { ClarificationQuestion, PipelineVersion } from "@/lib/api/pipelines";

const api = vi.hoisted(() => ({ revisePipeline: vi.fn() }));
vi.mock("@/lib/api/artifacts", () => ({
  getVersionArtifacts: vi.fn().mockResolvedValue({ compiler_version: "1.0.0", requires_review: false, source_kind: "dataset", targets: [], items: [] }),
  compileVersion: vi.fn(),
  getArtifact: vi.fn(),
  downloadPackage: vi.fn(),
  saveBlob: vi.fn(),
}));
vi.mock("@/lib/api/validation", () => ({
  getValidation: vi.fn().mockResolvedValue(null),
  validateVersion: vi.fn(),
}));
vi.mock("@/lib/api/pipelines", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/pipelines")>()),
  revisePipeline: api.revisePipeline,
}));
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;

function version(overrides: Partial<PipelineVersion>): PipelineVersion {
  return {
    id: "v-1",
    pipeline_id: "p-1",
    version: 1,
    status: "valid",
    requirement: "Clean orders",
    revision_instruction: null,
    source_kind: "dataset",
    dataset_id: "d-1",
    dataset_snapshot: { dataset_id: "d-1", name: "orders", row_count: 6, columns: [] },
    schema_fingerprint: "f",
    document_ids: [],
    policy_notes: [],
    spec: null,
    spec_hash: null,
    findings: [],
    policy_citations: [],
    clarification_questions: [],
    planning: { inference_calls: 1, prompt_tokens: 1298, completion_tokens: 432, duration_ms: 7800, policy_sources: 1 },
    created_by_user_id: null,
    created_at: "2026-11-28T10:00:00Z",
    ...overrides,
  };
}

const SPEC = {
  spec_version: "1.0",
  metadata: { name: "clean_orders", description: "Clean it", source_requirement: "x", generated_by: "llm" },
  source: { type: "csv", dataset_id: "d-1-aaaaaaaa", options: {} },
  schema: { columns: [{ name: "order_id", type: "string", nullable: false }] },
  steps: [
    { id: "dedupe", op: "remove_duplicates", params: { subset: ["order_id"], keep: "first" } },
    { id: "amount_range", op: "validate_range", params: { column: "amount", min: 0, max: 100000, on_failure: "reject_row" } },
  ],
  output: { type: "managed_dataset", dataset_name: "clean_orders", format: "csv" },
  quality: { max_rejected_ratio: 0.05, rejected_rows_output: true },
  execution: {},
  policy_references: [],
  assumptions: ["Output written as a workspace dataset."],
  warnings: [],
};

const noop = vi.fn();

describe("PipelineResult", () => {
  it("renders a valid plan as an ordered workflow with policy chips and token usage", () => {
    render(
      <PipelineResult
        version={version({
          spec: SPEC,
          spec_hash: "a".repeat(64),
          policy_citations: [
            {
              source_id: "S1", document_id: "doc", document_name: "Order Standard", chunk_id: "c",
              page_number: null, section: "Rules", excerpt: "Amounts must be between 0 and 100000.",
              requirement: "Amounts between 0 and 100000", applied_in_steps: ["amount_range"],
            },
          ],
        })}
        versions={[version({})]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    expect(screen.getAllByText("Structurally valid").length).toBe(2); // header + history
    expect(screen.getByText("Remove duplicates")).toBeTruthy();
    expect(screen.getByText(/amount in \[0, 100000\]/)).toBeTruthy();
    expect(screen.getByText("Policy S1")).toBeTruthy();
    expect(screen.getByText("Order Standard")).toBeTruthy();
    expect(screen.getByText("1,298 in / 432 out")).toBeTruthy();
    expect(screen.getByText("Output written as a workspace dataset.")).toBeTruthy();
  });

  it("shows one badge per policy source per step and keeps every citation (no duplicate keys)", () => {
    const cite = (requirement: string, steps: string[]) => ({
      source_id: "P1", origin: "provided" as const, document_id: null, document_name: "Sales Data Governance Policy",
      chunk_id: null, page_number: null, section: null, excerpt: "1. ... 6. ...", requirement, applied_in_steps: steps,
    });
    const citations = [
      cite("Amounts must not be null.", ["amount_range"]),
      cite("Amount must be between 0 and 100000.", ["amount_range"]),
      cite("Invalid records must be rejected without failing.", ["amount_range", "dedupe", "dedupe"]),
    ];
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <PipelineResult
        version={version({ spec: SPEC, spec_hash: "a".repeat(64), policy_citations: citations })}
        versions={[version({})]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    const duplicateKeys = errors.mock.calls.filter((c) => String(c[0]).includes("same key"));
    errors.mockRestore();
    expect(duplicateKeys).toEqual([]);
    const badge = screen.getByText(/Policy P1 ×3/);
    expect(badge.getAttribute("title")).toContain("Amount must be between 0 and 100000.");
    expect(screen.getByText(/^Policy P1$/)).toBeTruthy(); // dedupe step: one requirement, cited twice
    for (const c of citations) expect(screen.getByText(c.requirement)).toBeTruthy();
    const grouped = citationsByStep(citations);
    expect(grouped.get("amount_range")).toEqual([{ sourceId: "P1", requirements: citations.map((c) => c.requirement) }]);
    expect(grouped.get("dedupe")?.[0].requirements).toEqual(["Invalid records must be rejected without failing."]);
  });

  it("shows findings and never presents an invalid draft as a workflow", () => {
    render(
      <PipelineResult
        version={version({
          status: "invalid",
          spec: { steps: [{ id: "x", op: "run_python", params: {} }] },
          findings: [{ severity: "error", code: "unsupported_operation", path: "steps.0", message: "Input tag 'run_python' not allowed" }],
          planning: { inference_calls: 3 },
        })}
        versions={[]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    expect(screen.getByText("Failed validation")).toBeTruthy();
    expect(screen.getByText(/failed validation after 3 attempt/)).toBeTruthy();
    expect(screen.getByText("Rejected draft")).toBeTruthy();
    expect(screen.queryByText("Transformation workflow")).toBeNull();
    expect(screen.getByText(/unsupported_operation/)).toBeTruthy();
  });

  it("labels schema-only sources, policy-note citations and the model-context disclosure", () => {
    render(
      <PipelineResult
        version={version({
          source_kind: "schema",
          dataset_id: null,
          dataset_snapshot: { kind: "schema", dataset_id: null, name: "orders_export", row_count: null, columns: [] },
          spec: { ...SPEC, source: { type: "schema_only", schema_name: "orders_export", origin: "metadata_file" } },
          policy_citations: [
            {
              source_id: "P1", origin: "provided", document_id: null, document_name: "Finance standard", chunk_id: null,
              page_number: null, section: null, excerpt: "Amounts must never be negative.",
              requirement: "No negative amounts", applied_in_steps: ["amount_range"],
            },
          ],
          planning: {
            inference_calls: 1,
            llm_context: {
              provider: "openai_compatible", model: "qwen2.5:3b", source_kind: "schema", source_name: "orders_export",
              row_count_sent: false, columns_sent: 1, columns_omitted: 0, column_fields: ["name", "type", "nullable"],
              policy_notes: 1, policy_documents: "none", policy_max_chars: 6000, also_sent: [],
              never_sent: ["raw records", "sample values"],
            },
          },
        })}
        versions={[]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    expect(screen.getAllByText("Schema-only source").length).toBeGreaterThan(0);
    expect(screen.getByText(/must be bound to a dataset before execution/)).toBeTruthy();
    expect(screen.getByText("Policy note")).toBeTruthy();
    expect(screen.getByText("Finance standard")).toBeTruthy();
    expect(screen.getByText(/Never sent: raw records, sample values/)).toBeTruthy();
  });

  it("flags revisions that weaken a policy-backed step and never claims policy compliance", () => {
    render(
      <PipelineResult
        version={version({
          version: 2,
          spec: SPEC,
          requires_review: true,
          findings: [
            {
              severity: "warning",
              code: "policy_constraint_weakened",
              path: "steps.amount_range",
              message: "Step 'amount_range' implemented S1. Human review required before approval.",
            },
          ],
          planning: { inference_calls: 2, mandatory_baseline_version: 1 },
        })}
        versions={[]}
        latestVersion={2}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    expect(screen.getByText("Review required")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toMatch(/in version 1\. It must be reviewed before approval/);
    expect(screen.getByText(/compliance is checked by Validation & readiness below/)).toBeTruthy();
    expect(screen.getByText(/No blocking errors; human review required/)).toBeTruthy();
  });

  it("lists clarification questions", () => {
    const question: ClarificationQuestion = {
      id: "q1", question: "Which table?", kind: "text", options: [], suggested: [], allow_custom: true, source: "model",
    };
    render(
      <PipelineResult
        version={version({ status: "clarification_required", clarification_questions: [question], planning: { inference_calls: 0 } })}
        versions={[]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    expect(screen.getByText("Needs clarification")).toBeTruthy();
    expect(screen.getByText(/Which table\?/)).toBeTruthy();
    expect(screen.getByText(/Inference tokens/).nextSibling?.textContent).toBe("0 (no model call)");
    expect((screen.getByRole("button", { name: /Continue planning/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("answers schema-aware questions with suggested columns preselected", async () => {
    const user = userEvent.setup();
    const onRevised = vi.fn();
    api.revisePipeline.mockReset().mockResolvedValue({ pipeline: {}, version: {} });
    const keep: ClarificationQuestion = {
      id: "keep_columns", question: "Which columns should the output keep?", kind: "multi", source: "planner",
      options: [
        { value: "Region", label: "Region", description: "string" },
        { value: "Sales_Rep", label: "Sales_Rep", description: "string" },
        { value: "Region_and_Sales_Rep", label: "Region_and_Sales_Rep", description: "string; looks redundant" },
      ],
      suggested: ["Region", "Sales_Rep"], allow_custom: true, reason: "Suggested: all except Region_and_Sales_Rep.",
    };
    const cleaning: ClarificationQuestion = {
      id: "cleaning", question: "Which cleaning steps?", kind: "multi", source: "planner",
      options: [{ value: "dedupe_rows", label: "Remove exact duplicate rows" }, { value: "non_negative", label: "Reject negatives" }],
      suggested: ["dedupe_rows"], allow_custom: true,
    };
    render(
      <PipelineResult
        version={version({ status: "clarification_required", clarification_questions: [keep, cleaning], planning: { inference_calls: 0 } })}
        versions={[]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={onRevised}
      />,
    );
    expect(screen.getByText(/Nothing has been planned yet/)).toBeTruthy();
    expect((screen.getByRole("checkbox", { name: "Region" }) as HTMLButtonElement).getAttribute("data-state")).toBe("checked");
    expect((screen.getByRole("checkbox", { name: "Region_and_Sales_Rep" }) as HTMLButtonElement).getAttribute("data-state")).toBe("unchecked");
    await user.type(screen.getByLabelText("Other details for question 2"), "Discount between 0 and 1");
    await user.click(screen.getByRole("button", { name: /Continue planning/ }));
    expect(api.revisePipeline).toHaveBeenCalledWith("p-1", {
      base_version: 1,
      use_policies: false,
      answers: [
        { question_id: "keep_columns", values: ["Region", "Sales_Rep"], custom: null },
        { question_id: "cleaning", values: ["dedupe_rows"], custom: "Discount between 0 and 1" },
      ],
    });
    expect(onRevised).toHaveBeenCalled();
  });

  it("explains unsupported requirements", () => {
    render(
      <PipelineResult
        version={version({ status: "unsupported", planning: { inference_calls: 1, unsupported_reasons: ["Needs group by."] } })}
        versions={[]}
        latestVersion={1}
        onSelectVersion={noop}
        onRevised={noop}
      />,
    );
    expect(screen.getByText("Not supported")).toBeTruthy();
    expect(screen.getByText("Needs group by.")).toBeTruthy();
  });
});

describe("describeStep", () => {
  it("summarises typed parameters", () => {
    expect(describeStep({ id: "r", op: "rename_columns", params: { mapping: { a: "b" } } })).toBe("a → b");
    expect(
      describeStep({ id: "f", op: "filter_rows", params: { conditions: [{ column: "x", operator: "gt", value: 1 }], combine: "and" } }),
    ).toBe("x gt 1");
  });
});
