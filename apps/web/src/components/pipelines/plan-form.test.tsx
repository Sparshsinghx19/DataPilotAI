import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PlanForm } from "@/components/pipelines/plan-form";
import { readMetadataFile } from "@/components/pipelines/source-inputs";
import type { ContextPreview } from "@/lib/api/pipelines";

const api = vi.hoisted(() => ({
  previewContext: vi.fn(),
  planPipeline: vi.fn(),
  getPlanningProvider: vi.fn(),
}));

vi.mock("@/lib/api/pipelines", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/pipelines")>()),
  previewContext: api.previewContext,
  planPipeline: api.planPipeline,
  getPlanningProvider: api.getPlanningProvider,
}));
vi.mock("@/lib/api/datasets", () => ({
  listDatasets: vi.fn().mockResolvedValue({ items: [], total: 0 }),
}));
vi.mock("@/lib/api/knowledge", () => ({
  listDocuments: vi.fn().mockResolvedValue({ items: [], total: 0 }),
}));

// Radix Checkbox measures itself; jsdom has no ResizeObserver.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;

const PREVIEW: ContextPreview = {
  source_kind: "schema",
  name: "orders_export",
  row_count: null,
  columns: [{ name: "amount", type: "decimal", nullable: true }],
  schema_fingerprint: "f",
  dataset_context: '<dataset>\n  - "amount": decimal, nullable=true\n</dataset>',
  messages: null,
  prompt_sha256: null,
  policy_sources: [],
  disclosure: {
    provider: "openai_compatible",
    model: "qwen2.5:3b",
    source_kind: "schema",
    source_name: "orders_export",
    row_count_sent: false,
    columns_sent: 1,
    columns_omitted: 0,
    column_fields: ["name", "type", "nullable"],
    policy_notes: 1,
    policy_documents: "all",
    policy_max_chars: 6000,
    also_sent: ["requirement text"],
    never_sent: ["raw records", "sample values"],
  },
};

describe("PlanForm schema-only planning", () => {
  beforeEach(() => {
    api.previewContext.mockReset().mockResolvedValue(PREVIEW);
    api.planPipeline.mockReset();
    api.getPlanningProvider.mockReset().mockResolvedValue({
      configured: true,
      provider: "openai_compatible",
      model: "qwen2.5:3b",
      endpoint: { scope: "local", host: null },
      structured_output: "json_schema",
      max_inference_attempts: 3,
      max_output_tokens: 2048,
    });
  });

  it("plans from a manual schema with a policy note and discloses the model context", async () => {
    const user = userEvent.setup();
    api.planPipeline.mockReturnValue(new Promise(() => {}));
    render(<PlanForm onPlanned={vi.fn()} />);
    await waitFor(() => expect(screen.queryByText("Loading datasets…")).toBeNull());

    await user.click(screen.getByRole("radio", { name: /Schema only/ }));
    await user.click(screen.getByRole("tab", { name: "Define manually" }));
    await user.type(screen.getByLabelText("Source name"), "orders_export");
    await user.type(screen.getByLabelText("Column 1 name"), "amount");
    await user.selectOptions(screen.getByLabelText("Column 1 type"), "decimal");
    await user.click(screen.getByRole("button", { name: /Add policy note/ }));
    await user.type(screen.getByLabelText("Policy note 1 title"), "Finance");
    await user.type(screen.getByLabelText("Policy note 1 text"), "Amounts must never be negative.");

    await user.click(screen.getByRole("button", { name: /preview model context/ }));
    expect(await screen.findByText(/Never sent: raw records, sample values/)).toBeTruthy();
    const choice = api.previewContext.mock.calls[0][0];
    expect(choice.dataset_id).toBeUndefined();
    expect(choice.schema_source).toEqual({
      format: "datapilot.schema.v1",
      name: "orders_export",
      origin: "manual",
      columns: [{ name: "amount", type: "decimal", nullable: true }],
    });
    expect(choice.policy_notes).toEqual([{ title: "Finance", text: "Amounts must never be negative." }]);

    await user.type(screen.getByLabelText("Requirement"), "Reject negative amounts please.");
    // Provider disclosed before inference.
    expect(screen.getByTestId("provider-disclosure").textContent).toMatch(/qwen2\.5:3b.*local endpoint/);
    // With a requirement, the preview asks for the exact first request.
    api.previewContext.mockResolvedValueOnce({
      ...PREVIEW,
      messages: [
        { role: "system", content: "You are DataPilot's pipeline planner." },
        { role: "user", content: "<requirement>\nReject negative amounts please.\n</requirement>" },
      ],
      prompt_sha256: "ab".repeat(32),
    });
    await user.click(screen.getByRole("button", { name: /preview model context/ }));
    expect(api.previewContext.mock.calls[1][0].requirement).toBe("Reject negative amounts please.");
    expect(await screen.findByText(/Exact first request \(2 messages/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: /Generate plan/ }));
    expect(api.planPipeline).toHaveBeenCalledWith(
      expect.objectContaining({ requirement: "Reject negative amounts please.", schema_source: choice.schema_source }),
    );
    expect(screen.getByRole("status").textContent).toMatch(/Planning/);
  });

  it("validates an uploaded metadata file on the server before planning", async () => {
    const user = userEvent.setup();
    render(<PlanForm onPlanned={vi.fn()} />);
    await waitFor(() => expect(screen.queryByText("Loading datasets…")).toBeNull());
    await user.click(screen.getByRole("radio", { name: /Schema only/ }));
    const file = new File(
      [JSON.stringify({ format: "datapilot.schema.v1", name: "orders_export", columns: [{ name: "amount", type: "decimal" }] })],
      "orders.schema.json",
      { type: "application/json" },
    );
    await user.upload(screen.getByLabelText(/Metadata file/), file);
    await waitFor(() => expect(api.previewContext).toHaveBeenCalled());
    expect(api.previewContext.mock.calls[0][0].schema_source.origin).toBe("metadata_file");
    expect(await screen.findByText(/Loaded/)).toBeTruthy();
  });

  it("does not keep a metadata file the server rejected", async () => {
    const user = userEvent.setup();
    api.previewContext.mockRejectedValueOnce(new Error("The request is invalid."));
    render(<PlanForm onPlanned={vi.fn()} />);
    await waitFor(() => expect(screen.queryByText("Loading datasets…")).toBeNull());
    await user.click(screen.getByRole("radio", { name: /Schema only/ }));
    const file = new File([JSON.stringify({ name: "x", columns: [{ name: "a", type: "string", sample_values: ["1"] }] })], "bad.json");
    await user.upload(screen.getByLabelText(/Metadata file/), file);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByText(/Loaded/)).toBeNull();
    await user.type(screen.getByLabelText("Requirement"), "Plan something useful please.");
    expect((screen.getByRole("button", { name: /Generate plan/ }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("readMetadataFile", () => {
  it("rejects oversized, non-JSON and non-object files", async () => {
    await expect(readMetadataFile(new File(["x".repeat(1024 * 1024 + 1)], "big.json"))).rejects.toThrow(/1 MB/);
    await expect(readMetadataFile(new File(["{not json"], "bad.json"))).rejects.toThrow(/valid JSON/);
    await expect(readMetadataFile(new File(["[1,2]"], "arr.json"))).rejects.toThrow(/one JSON object/);
  });
});
