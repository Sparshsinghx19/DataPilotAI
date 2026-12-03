import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { coverageKeys, ValidationWorkspace } from "@/components/pipelines/validation-workspace";
import type { ValidationResponse } from "@/lib/api/validation";

const api = vi.hoisted(() => ({ getValidation: vi.fn(), validateVersion: vi.fn() }));
vi.mock("@/lib/api/validation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/validation")>()),
  getValidation: api.getValidation,
  validateVersion: api.validateVersion,
}));

function response(overrides: Partial<ValidationResponse> = {}): ValidationResponse {
  return {
    id: "r1",
    pipeline_id: "p-1",
    version: 1,
    outcome: "validation_failed",
    ready: false,
    stale: false,
    stale_reasons: [],
    cached: false,
    spec_hash: "abcdef0123456789",
    validator_version: "1.0.0",
    compiler_version: "1.2.1",
    created_at: "2026-12-03T00:00:00Z",
    report: {
      outcome: "validation_failed",
      checks: {
        structurally_valid: true,
        requirements_satisfied: false,
        policy_checks_passed: true,
        semantic_checks_passed: true,
        synthetic_tests_passed: true,
        ready_for_human_approval: false,
      },
      summary: { blocking: 1, review: 0, warnings: 0, requirements: { total: 2, satisfied: 1, violated: 1 }, policies: { total: 0 } },
      requirements: [
        {
          constraint: {
            id: "REQ-1", kind: "cast", columns: ["order_date"], params: { type: "date" }, text: "Convert order_date to dates.",
            source: "requirement", source_ref: null, modality: "requested", ambiguity: null,
          },
          status: "violated", evidence: ["c"], message: "order_date must become date, but the plan casts it to timestamp.",
          code: "incorrect_type", suggestion: "Cast order_date to date instead of timestamp.",
        },
      ],
      policies: [],
      issues: [
        {
          layer: "requirements", severity: "blocking", code: "incorrect_type",
          message: "REQ-1: order_date must become date, but the plan casts it to timestamp.", path: "REQ-1",
          evidence: {}, suggestion: "Cast order_date to date instead of timestamp.",
        },
      ],
      synthetic: {
        fixtures: [{ name: "main", purpose: "valid row; null order_date", rows: 4 }],
        runs: [
          { target: "pandas", status: "passed", detail: "", duration_ms: 400, fixtures: [{ fixture: "main", passed: true, problems: [] }] },
          { target: "sql", status: "unavailable", detail: "No isolated verification database is configured.", duration_ms: null, fixtures: [] },
        ],
        oracle: "independent",
      },
      targets: { pandas: { compatible: true, problems: [] } },
      impact: {
        evidence: "records", evidence_note: null,
        columns: { input: 3, output: 3, removed: [], renamed: {}, retyped: [{ column: "order_date", from: "string", to: "timestamp" }] },
        potential_rejection: [{ step: "c", basis: "unknown", estimate: null }],
        intentional_removal: [], information_loss: [], actual_results: "not part of validation (synthetic data only); each approved execution records its actual results",
      },
      metrics: { duration_ms: 512.4, model_calls: 0, inference_tokens: 0 },
      limitations: ["Readiness is not approval."],
    },
    ...overrides,
  };
}

describe("ValidationWorkspace", () => {
  it("offers to validate an unvalidated version", async () => {
    api.getValidation.mockResolvedValue(null);
    api.validateVersion.mockResolvedValue(response());
    render(<ValidationWorkspace pipelineId="p-1" version={1} />);
    await screen.findByText(/has not been run for this version/);
    await userEvent.click(screen.getByRole("button", { name: /^Validate$/ }));
    expect(api.validateVersion).toHaveBeenCalledWith("p-1", 1, false);
    expect(await screen.findByText("Validation failed")).toBeTruthy();
  });

  it("explains a failure with evidence and a suggested revision", async () => {
    api.getValidation.mockResolvedValue(response());
    const onSuggest = vi.fn();
    render(<ValidationWorkspace pipelineId="p-1" version={1} onSuggest={onSuggest} />);
    expect(await screen.findByText("Blocking issues (1)")).toBeTruthy();
    expect(screen.getByText(/Requirements satisfied/).textContent).toContain("no");
    expect(screen.getByText(/Structurally valid/).textContent).toContain("yes");
    expect(screen.getByText(/2 extracted · 1 satisfied · 1 violated/)).toBeTruthy();
    expect(screen.getByText(/No isolated verification database/)).toBeTruthy();
    expect(screen.getByText(/0 model calls/)).toBeTruthy();
    await userEvent.click(screen.getAllByRole("button", { name: /Use as revision instruction/ })[0]);
    expect(onSuggest).toHaveBeenCalledWith("Cast order_date to date instead of timestamp.");
  });

  it("never presents a stale report as ready", async () => {
    api.getValidation.mockResolvedValue(
      response({ outcome: "ready_for_approval", ready: false, stale: true, stale_reasons: ["the specification changed"] }),
    );
    render(<ValidationWorkspace pipelineId="p-1" version={1} />);
    await waitFor(() => expect(screen.getByText(/Stale: the specification changed/)).toBeTruthy());
    await userEvent.click(screen.getByRole("button", { name: /Re-run validation/ }));
    expect(api.validateVersion).toHaveBeenCalledWith("p-1", 1, true);
  });

  it("renders historical reports with a repeated constraint id without React key warnings", async () => {
    // Reports from validator 1.2.1 and earlier could give two clarification answers the id REQ-1.
    const base = response();
    const item = (id: string, kind: string, column: string, text: string, source = "clarification") => ({
      constraint: { id, kind, columns: [column], params: kind === "rejected_operation" ? { op: "validate_range" } : {}, text, source, source_ref: null, modality: "requested", ambiguity: null },
      status: "satisfied", evidence: ["s"], message: `${column} ok.`, code: null, suggestion: null,
    });
    const requirements = [
      item("REQ-1", "cast", "Sale_Date", "Accepted: Cast to date, reject unparseable rows."),
      item("REQ-1", "drop_column", "Region_and_Sales_Rep", "Accepted: Remove Region_and_Sales_Rep."),
      item("DEC-reject-validate_range-Discount", "rejected_operation", "Discount", "Rejected recommendation", "decision"),
    ] as unknown as ValidationResponse["report"]["requirements"];
    api.getValidation.mockResolvedValue(
      response({
        outcome: "ready_for_approval",
        ready: true,
        report: { ...base.report, outcome: "ready_for_approval", requirements, issues: [], summary: { ...base.report.summary, blocking: 0, requirements: { total: 3, satisfied: 3 } } },
      }),
    );
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    render(<ValidationWorkspace pipelineId="p-1" version={1} />);
    expect(await screen.findByText("Sale_Date ok.")).toBeTruthy();
    expect(screen.getByText("Region_and_Sales_Rep ok.")).toBeTruthy();
    expect(screen.getByText("Discount ok.")).toBeTruthy();
    expect(screen.getAllByText(/identifier repeated in this older report/)).toHaveLength(2);
    const keyWarnings = errors.mock.calls.filter((c) => c.some((a) => typeof a === "string" && /same key|unique "key"/.test(a)));
    expect(keyWarnings).toEqual([]);
    errors.mockRestore();
  });

  it("derives distinct, deterministic keys from provenance and content", () => {
    const c = (id: string, column: string) =>
      ({ constraint: { id, kind: "cast", columns: [column], params: {}, text: "t", source: "clarification", source_ref: null, modality: "requested", ambiguity: null } }) as unknown as Parameters<typeof coverageKeys>[0][number];
    const items = [c("REQ-1", "a"), c("REQ-1", "b"), c("REQ-1", "a")];
    const keys = coverageKeys(items);
    expect(new Set(keys).size).toBe(3);
    expect(coverageKeys(items)).toEqual(keys);
    expect(keys[2]).toBe(`${keys[0]}#2`);
  });
});
