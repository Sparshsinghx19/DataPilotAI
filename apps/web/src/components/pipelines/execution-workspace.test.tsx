import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { approvalBlockers, BindingView, currentStage, ExecutionWorkspace, limitRows, nextAction, runBlockers } from "@/components/pipelines/execution-workspace";
import type { Approval, Binding, Capabilities, Execution } from "@/lib/api/executions";
import type { ValidationResponse } from "@/lib/api/validation";

const api = vi.hoisted(() => ({
  getValidation: vi.fn(),
  getCapabilities: vi.fn(),
  listDatasets: vi.fn(),
  listApprovals: vi.fn(),
  listExecutions: vi.fn(),
  checkBinding: vi.fn(),
  approve: vi.fn(),
  startExecution: vi.fn(),
  getExecution: vi.fn(),
  cancelExecution: vi.fn(),
  getOutputPreview: vi.fn(),
  getRejected: vi.fn(),
  getExecutionLogs: vi.fn(),
}));
vi.mock("@/lib/api/operations", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/operations")>()),
  listSchedules: vi.fn().mockResolvedValue({ items: [], total: 0, offset: 0, limit: 50 }),
}));
vi.mock("@/lib/api/validation", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/validation")>()),
  getValidation: api.getValidation,
}));
vi.mock("@/lib/api/datasets", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/datasets")>()),
  listDatasets: api.listDatasets,
}));
vi.mock("@/lib/api/executions", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/executions")>()),
  getCapabilities: api.getCapabilities,
  listApprovals: api.listApprovals,
  listExecutions: api.listExecutions,
  checkBinding: api.checkBinding,
  approve: api.approve,
  startExecution: api.startExecution,
  getExecution: api.getExecution,
  cancelExecution: api.cancelExecution,
  getOutputPreview: api.getOutputPreview,
  getRejected: api.getRejected,
  getExecutionLogs: api.getExecutionLogs,
}));

const validation = (overrides: Partial<ValidationResponse> = {}) =>
  ({
    id: "report-1",
    pipeline_id: "p-1",
    version: 1,
    outcome: "ready_for_approval",
    ready: true,
    stale: false,
    stale_reasons: [],
    cached: true,
    spec_hash: "a".repeat(64),
    validator_version: "1.2.0",
    compiler_version: "1.2.1",
    created_at: "2026-12-03T10:00:00Z",
    report: {} as ValidationResponse["report"],
    ...overrides,
  }) as ValidationResponse;

const caps: Capabilities = {
  sandbox: { mode: "docker", isolation: "container", available: true, reason: null, runner_image: "datapilot-runner:1" },
  targets: {
    pandas: { compilation: true, synthetic_validation: "x", runtime_verified: true, managed_execution: true, external_execution: true },
  },
  limits: { cpus: 1, memory_mb: 768, timeout_seconds: 300, pids: 64, tmpfs_mb: 256, max_input_bytes: 104857600, max_output_bytes: 209715200, max_input_rows: 2000000, approval_ttl_hours: 168 },
};

const binding: Binding = {
  dataset_id: "d-1",
  dataset_name: "sales_data",
  dataset_checksum: "c".repeat(64),
  dataset_rows: 1000,
  dataset_bytes: 1,
  source_kind: "dataset",
  expected: [{ name: "Sale_Date", type: "string", nullable: false }],
  actual: [{ name: "Sale_Date", type: "string", nullable: false }],
  matched: ["Sale_Date"],
  missing: [],
  additional: [],
  order_matches: true,
  types: [{ column: "Sale_Date", expected: "string", actual: "string", status: "compatible", message: "" }],
  findings: [],
  compatible: true,
};

const approval = (overrides: Partial<Approval> = {}) =>
  ({
    id: "ap-1",
    pipeline_id: "p-1",
    version: 1,
    target: "pandas",
    state: "valid",
    invalid_reasons: [],
    spec_hash: "a".repeat(64),
    artifact_id: "art-1",
    package_sha256: "b".repeat(64),
    compiler_version: "1.2.1",
    validator_version: "1.2.0",
    validation_report_id: "report-1",
    report_sha256: "e".repeat(64),
    policy_context_hash: "f".repeat(64),
    dataset_id: "d-1",
    dataset_checksum: "c".repeat(64),
    binding,
    limits: {},
    failure_policy: { mode: "reject_and_continue" },
    approved_by_user_id: "u",
    created_at: "2026-12-03T10:00:00Z",
    expires_at: "2026-12-10T10:00:00Z",
    revoked_at: null,
    revocation_reason: null,
    ...overrides,
  }) as Approval;

const execution = (overrides: Partial<Execution> = {}) =>
  ({
    id: "ex-1",
    pipeline_id: "p-1",
    version: 1,
    approval_id: "ap-1",
    artifact_id: "art-1",
    dataset_id: "d-1",
    target: "pandas",
    backend: "docker",
    status: "queued",
    terminal: false,
    attempts: 0,
    worker_id: null,
    runner_image: null,
    created_at: "2026-12-03T10:01:00Z",
    enqueued_at: null,
    started_at: null,
    heartbeat_at: null,
    finished_at: null,
    duration_ms: null,
    failure_code: null,
    failure_reason: null,
    metrics: {},
    warnings: [],
    has_output: false,
    has_rejected: false,
    output_bytes: null,
    output_sha256: null,
    rejected_bytes: null,
    outputs_purged_at: null,
    saved_dataset_id: null,
    ...overrides,
  }) as Execution;

describe("runBlockers / currentStage", () => {
  it("explains every unmet prerequisite", () => {
    const out = runBlockers({ validation: null, capabilities: { ...caps, sandbox: { ...caps.sandbox, available: false, reason: "Docker is down." } }, approval: null, active: null });
    expect(out.join(" ")).toMatch(/Docker is down/);
    expect(out.join(" ")).toMatch(/Run advanced validation first/);
    expect(out.join(" ")).toMatch(/Approve the execution configuration in step 2/);
  });
  it("blocks stale or non-ready reports and invalid approvals", () => {
    expect(runBlockers({ validation: validation({ stale: true, stale_reasons: ["the validator was upgraded"] }), capabilities: caps, approval: approval(), active: null })[0]).toMatch(/stale/);
    expect(runBlockers({ validation: validation({ outcome: "review_required" }), capabilities: caps, approval: approval(), active: null })[0]).toMatch(/review required/);
    expect(runBlockers({ validation: validation(), capabilities: caps, approval: approval({ state: "revoked" }), active: null })[0]).toMatch(/revoked/);
    expect(runBlockers({ validation: validation(), capabilities: caps, approval: approval(), active: execution() })[0]).toMatch(/in progress/);
    expect(runBlockers({ validation: validation(), capabilities: caps, approval: approval(), active: null })).toEqual([]);
  });
  it("derives the stage from validation, approval and run", () => {
    expect(currentStage(null, null, null)).toBe("structural");
    expect(currentStage(validation({ outcome: "review_required" }), null, null)).toBe("validated");
    expect(currentStage(validation(), null, null)).toBe("ready");
    expect(currentStage(validation(), approval(), null)).toBe("approved");
    expect(currentStage(validation(), approval(), execution())).toBe("queued");
    expect(currentStage(validation(), approval(), execution({ status: "running" }))).toBe("running");
    expect(currentStage(validation(), approval(), execution({ status: "succeeded", terminal: true }))).toBe("finished");
  });
});

describe("approvalBlockers / limitRows / nextAction", () => {
  const issue = (resolvable: boolean) => ({ layer: "requirements", severity: "review", code: "untraced_value_change", message: "m", path: null, suggestion: null, evidence: {}, fingerprint: "fp", resolvable });
  it("lists the next required actions in order", () => {
    const none = approvalBlockers({ validation: null, capabilities: caps, datasetId: "", binding: null });
    expect(none[0]).toMatch(/Run advanced validation/);
    expect(none[1]).toMatch(/Select an input dataset/);
    // the historical report: 4 review findings, only 1 eligible for reviewer confirmation
    const review = validation({ outcome: "review_required", report: { issues: [issue(true), issue(false), issue(false), issue(false)] } as unknown as ValidationResponse["report"] });
    const out = approvalBlockers({ validation: review, capabilities: caps, datasetId: "d-1", binding: { ...binding, compatible: false } });
    expect(out[0]).toBe("Validation reports 4 review findings (1 can be confirmed by a reviewer, 3 need a revision).");
    expect(out[1]).toMatch(/Revise the plan to fix 3 findings that a reviewer cannot confirm/);
    expect(out[2]).toMatch(/Confirm 1 eligible finding .*Confirm as reviewer/);
    expect(out[3]).toMatch(/columns and types match/);
    const blocked = validation({ outcome: "validation_failed", report: { issues: [{ ...issue(false), severity: "blocking" }, issue(true)] } as unknown as ValidationResponse["report"] });
    const failed = approvalBlockers({ validation: blocked, capabilities: caps, datasetId: "d-1", binding });
    expect(failed[0]).toBe("Validation reports 1 blocking issue and 1 review finding (1 can be confirmed by a reviewer, 0 need a revision).");
    expect(failed[1]).toMatch(/fix 1 finding that a reviewer cannot confirm/);
    expect(approvalBlockers({ validation: validation(), capabilities: caps, datasetId: "d-1", binding })).toEqual([]);
  });
  it("formats only the limits the API returned", () => {
    expect(limitRows(caps.limits)).toEqual([
      { label: "CPU", value: "1 CPU" },
      { label: "Memory limit", value: "768 MB" },
      { label: "Maximum duration", value: "5 min" },
      { label: "Process limit", value: "64" },
      { label: "Scratch space", value: "256 MB" },
      { label: "Maximum input size", value: expect.stringMatching(/100(\.0)? MB/) },
      { label: "Maximum input rows", value: (2000000).toLocaleString() },
      { label: "Maximum output size", value: expect.stringMatching(/200(\.0)? MB/) },
    ]);
    expect(limitRows({ memory_mb: 512 })).toEqual([{ label: "Memory limit", value: "512 MB" }]);
    expect(limitRows(undefined)).toEqual([]);
  });
  it("names one next step", () => {
    expect(nextAction({ approveBlockers: ["Run advanced validation."], runBlockers: [], approved: false, selected: null })).toBe("Run advanced validation.");
    expect(nextAction({ approveBlockers: [], runBlockers: [], approved: true, selected: null })).toMatch(/Run the pipeline/);
    expect(nextAction({ approveBlockers: [], runBlockers: [], approved: true, selected: execution({ status: "succeeded", terminal: true }) })).toMatch(/Inspect the results/);
  });
});

describe("ExecutionWorkspace", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.getValidation.mockResolvedValue(validation());
    api.getCapabilities.mockResolvedValue(caps);
    api.listDatasets.mockResolvedValue({ items: [{ id: "d-1", name: "sales_data", row_count: 1000 }], total: 1, limit: 100, offset: 0 });
    api.checkBinding.mockResolvedValue(binding);
    api.listExecutions.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 10 });
  });

  it("keeps Run disabled until approved, then runs, polls and stops at a terminal state", async () => {
    api.listApprovals.mockResolvedValue([]);
    api.approve.mockResolvedValue(approval());
    api.startExecution.mockResolvedValue(execution());
    api.getExecution.mockResolvedValueOnce(execution({ status: "running", attempts: 1 })).mockResolvedValue(
      execution({
        status: "succeeded",
        terminal: true,
        attempts: 1,
        has_output: true,
        metrics: { input_rows: 1000, output_rows: 1000, rejected_rows: 0, filtered_rows: 0, deduplicated_rows: 0, rejection_basis_points: 0, input_columns: 14, output_columns: 13, columns_removed: ["Region_and_Sales_Rep"], columns_retyped: { Sale_Date: "date" }, llm_calls: 0 },
      }),
    );
    api.getOutputPreview.mockResolvedValue({ columns: ["Sale_Date"], rows: [["2024-01-02"]], offset: 0, limit: 25, total: 1000 });
    const user = userEvent.setup();
    render(<ExecutionWorkspace pipelineId="p-1" version={1} plannedDatasetId="d-1" />);

    const run = await screen.findByRole("button", { name: /run pipeline/i });
    // the effective configuration is shown before approval, from the API's values
    const config = screen.getByLabelText("Execution configuration");
    expect(config.textContent).toMatch(/768 MB/);
    expect(config.textContent).toMatch(/1 CPU/);
    expect(config.textContent).toMatch(/5 min/);
    expect(config.textContent).toMatch(/168 hours from approval/);
    expect(config.textContent).toMatch(/v1/);
    expect((run as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/Approve the execution configuration in step 2/)).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/1 of 1 declared columns matched/)).toBeTruthy());

    await user.click(screen.getByRole("checkbox", { name: /confirm the execution configuration/i }));
    await user.click(screen.getByRole("button", { name: /^approve$/i }));
    await waitFor(() => expect(screen.getByText(/Approved .* expires/)).toBeTruthy());
    expect(api.approve).toHaveBeenCalledWith("p-1", 1, "pandas", "d-1");

    await waitFor(() => expect((screen.getByRole("button", { name: /run pipeline/i }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(screen.getByRole("button", { name: /run pipeline/i }));
    expect(api.startExecution).toHaveBeenCalledWith("ap-1", expect.any(String));
    await waitFor(() => expect(screen.getAllByText("Completed").length).toBeGreaterThan(0), { timeout: 8000 });
    expect(api.getExecution).toHaveBeenCalledTimes(2); // stopped polling at the terminal state
    expect(screen.getByText(/Measured by this run/)).toBeTruthy();
    expect(screen.getByText(/removed Region_and_Sales_Rep/)).toBeTruthy();
    expect(await screen.findByText("2024-01-02")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 2500));
    expect(api.getExecution).toHaveBeenCalledTimes(2);
  }, 20_000);

  it("shows failed runs without results and explains blocked approval", async () => {
    api.getValidation.mockResolvedValue(validation({ outcome: "review_required" }));
    api.listApprovals.mockResolvedValue([]);
    api.listExecutions.mockResolvedValue({
      items: [execution({ status: "failed", terminal: true, failure_code: "failure_policy_triggered", failure_reason: "40 of 100 rows rejected; the limit is 5 (5%)", metrics: { failure: { rows_read: 100, rows_rejected: 40, limit_rows: 5 } } })],
      total: 1,
      offset: 0,
      limit: 10,
    });
    render(<ExecutionWorkspace pipelineId="p-1" version={1} plannedDatasetId="d-1" />);
    expect(await screen.findByText(/failure_policy_triggered/)).toBeTruthy();
    expect(screen.getAllByText(/No output was published/).length).toBeGreaterThan(0);
    expect((screen.getByRole("button", { name: /^approve$/i }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getAllByText(/Validation needs review before approval/).length).toBeGreaterThan(0);
  });
});

describe("BindingView", () => {
  it("separates schema compatibility from dataset authorization", () => {
    render(
      <BindingView
        binding={{
          ...binding,
          compatible: false,
          findings: [{ severity: "blocking", code: "dataset_plan_mismatch", message: "This plan was built for a different registered dataset." }],
        }}
      />,
    );
    expect(screen.getByText("Compatible")).toBeTruthy();
    expect(screen.getByText(/1 of 1 declared columns matched/)).toBeTruthy();
    expect(screen.getByText("Not authorized for this plan")).toBeTruthy();
    expect(screen.getByText(/reusable schema-only plan/)).toBeTruthy();
  });

  it("reports a real schema problem as not compatible", () => {
    render(
      <BindingView
        binding={{
          ...binding,
          compatible: false,
          missing: ["amount"],
          findings: [{ severity: "blocking", code: "missing_columns", message: "Missing required columns: amount." }],
        }}
      />,
    );
    expect(screen.getByText("Not compatible")).toBeTruthy();
    expect(screen.getByText("Blocked by the schema check")).toBeTruthy();
    expect(screen.queryByText("Not authorized for this plan")).toBeNull();
    expect(screen.getByText("Missing required columns: amount.")).toBeTruthy();
  });
});
