import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { DatasetList } from "@/components/datasets/dataset-list";
import { failingValue, RejectedRecords } from "@/components/pipelines/rejected-records";
import { analyseFlow, WorkflowCanvas } from "@/components/pipelines/workflow-canvas";
import type { RejectedPage } from "@/lib/api/executions";
import type { PipelineSpec } from "@/lib/api/pipelines";
import type { Dataset } from "@/lib/api/types";

const api = vi.hoisted(() => ({ getRejected: vi.fn() }));
vi.mock("@/lib/api/executions", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/executions")>()),
  getRejected: api.getRejected,
}));

const SPEC = {
  spec_version: "1.1",
  metadata: { name: "clean_sales", description: "d", source_requirement: "r", generated_by: "llm" },
  source: { type: "csv", dataset_id: "d-1-aaaaaaaa", options: {} },
  schema: {
    columns: [
      { name: "id", type: "string", nullable: false },
      { name: "amount", type: "string", nullable: true },
      { name: "region_rep", type: "string", nullable: true },
    ],
  },
  steps: [
    { id: "keep", op: "select_columns", params: { columns: ["id", "amount"] } },
    { id: "cast", op: "cast_types", params: { casts: { amount: "float" }, on_error: "set_null" } },
    { id: "rename", op: "rename_columns", params: { mapping: { amount: "sales_amount" } } },
    { id: "range", op: "validate_range", params: { column: "sales_amount", min: 0, on_failure: "fail_pipeline" } },
  ],
  output: { type: "managed_dataset", dataset_name: "clean_sales", format: "csv" },
  quality: { failure_policy: "reject_and_continue", rejection_threshold_percent: null },
  execution: {},
  policy_references: [],
  assumptions: [],
  warnings: [],
} as unknown as PipelineSpec;

describe("analyseFlow", () => {
  it("follows columns, renames and types through the plan and flags information loss", () => {
    const flow = analyseFlow(SPEC);
    expect(flow[0].dropped).toEqual(["region_rep"]);
    expect(flow[0].loss[0]).toEqual({ level: "columns", text: "Drops 1 column" });
    expect(flow[1].typeChanges).toEqual([["amount", "string", "float"]]);
    expect(flow[1].loss.map((l) => l.level)).toEqual(["values"]);
    expect(flow[2].after).toEqual(["id", "sales_amount"]);
    expect(flow[2].dropped).toEqual([]); // a rename is not a removal
    expect(flow[3].loss.map((l) => l.level)).toEqual(["stop"]);
  });
});

describe("WorkflowCanvas", () => {
  it("renders every step as a selectable node with policy badges, and nothing editable", async () => {
    const onSelect = vi.fn();
    render(<WorkflowCanvas spec={SPEC} citedSteps={new Map([["range", [{ sourceId: "P1", requirements: ["Amounts are never negative"] }]]])} selected={null} onSelect={onSelect} />);
    expect(screen.getByRole("button", { name: /Step 1: Select columns \(keep\)/ })).toBeTruthy();
    expect(screen.getByText("Policy P1")).toBeTruthy();
    expect(screen.getByText("Drops 1 column")).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: /Step 4: Validate range/ }));
    expect(onSelect).toHaveBeenCalledWith("range");
  });

  it("shows node details in a drawer over the canvas and closes it with Escape", async () => {
    const onSelect = vi.fn();
    const { rerender } = render(<WorkflowCanvas spec={SPEC} citedSteps={new Map()} selected={null} onSelect={onSelect} inspector={null} />);
    expect(screen.queryByRole("dialog", { name: "Node details" })).toBeNull();
    rerender(<WorkflowCanvas spec={SPEC} citedSteps={new Map()} selected="range" onSelect={onSelect} inspector={<p>Range details</p>} />);
    const drawer = screen.getByRole("dialog", { name: "Node details" });
    expect(drawer.textContent).toContain("Range details");
    // The canvas keeps every node while the drawer is open.
    expect(screen.getByRole("button", { name: /Step 4: Validate range/ })).toBeTruthy();
    screen.getByRole("button", { name: /Step 4: Validate range/ }).focus();
    await userEvent.setup().keyboard("{Escape}");
    expect(onSelect).toHaveBeenCalledWith(null);
    expect(screen.getByRole("button", { name: "Fit workflow to view" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Full screen" })).toBeTruthy();
  });
});

const PAGE: RejectedPage = {
  items: [
    { input_row: 17, step_id: "range", column: "amount", reason: "below minimum", category: "validation", record: { id: "A-17", amount: "-4", region: "EU" } },
    { input_row: 23, step_id: "dedupe", column: null, reason: "duplicate", category: "dedupe", record: { id: "A-23", amount: "9", region: "US" } },
  ],
  total: 2,
  offset: 0,
  limit: 25,
  reasons: [
    { step_id: "range", reason: "below minimum", category: "validation", count: 1 },
    { step_id: "dedupe", reason: "duplicate", category: "dedupe", count: 1 },
  ],
  failure_policy: null,
};

describe("RejectedRecords", () => {
  it("shows the failing value, expands to the full record and filters by reason", async () => {
    api.getRejected.mockResolvedValue(PAGE);
    const user = userEvent.setup();
    render(<RejectedRecords executionId="e-1" />);
    expect(await screen.findByText("-4")).toBeTruthy();
    expect(screen.getByText("whole row")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Show record from source row 17" }));
    const fields = screen.getByText("region").closest("dl") as HTMLElement;
    expect(within(fields).getByText("EU")).toBeTruthy();
    await user.click(screen.getByRole("radio", { name: "JSON" }));
    expect(screen.getByText(/"region": "EU"/)).toBeTruthy();
    await user.click(screen.getByRole("radio", { name: /duplicate/ }));
    await waitFor(() => expect(api.getRejected).toHaveBeenLastCalledWith("e-1", { offset: 0, limit: 25, reason: "duplicate" }, expect.anything()));
  });

  it("treats a missing column as a whole-row rejection", () => {
    expect(failingValue(PAGE.items[1]).present).toBe(false);
    expect(failingValue({ ...PAGE.items[0], record: { amount: "" } }).text).toBe("(empty)");
  });
});

const ds = (o: Partial<Dataset>): Dataset => ({
  id: "x",
  name: "x",
  original_filename: "x.csv",
  file_extension: "csv",
  content_type: "text/csv",
  file_size_bytes: 10,
  checksum_sha256: "c",
  row_count: 1,
  column_count: 1,
  source_execution_id: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  ...o,
});

describe("DatasetList", () => {
  it("sorts, filters by origin and searches", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(
      <DatasetList
        datasets={[
          ds({ id: "a", name: "alpha", row_count: 5 }),
          ds({ id: "b", name: "beta", row_count: 50, source_execution_id: "e-123456789" }),
        ]}
        onSelectDataset={onSelect}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Records" }));
    const names = () => screen.getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell")[0].textContent ?? "");
    expect(names()[0]).toContain("beta");
    await user.click(screen.getByRole("radio", { name: /Uploaded/ }));
    expect(names()).toHaveLength(1);
    expect(names()[0]).toContain("alpha");
    await user.click(screen.getByRole("radio", { name: /All/ }));
    await user.type(screen.getByPlaceholderText("Search by name or file"), "bet");
    expect(names()).toHaveLength(1);
    await user.click(screen.getAllByRole("row")[1]);
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ id: "b" }));
  });
});
