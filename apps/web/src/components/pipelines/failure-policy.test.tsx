import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_POLICY,
  FailurePolicyFields,
  FailurePolicySection,
  toQualityPolicy,
  type PolicyDraft,
} from "@/components/pipelines/failure-policy";
import { formatDuration, tokenUsage } from "@/components/pipelines/pipeline-result";
import type { PipelineVersion } from "@/lib/api/pipelines";
import { parsePercent, percentText, rejectionLimit, thresholdExceeded } from "@/lib/quality";

const api = vi.hoisted(() => ({ revisePipeline: vi.fn() }));
vi.mock("@/lib/api/pipelines", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/pipelines")>()),
  revisePipeline: api.revisePipeline,
}));

describe("failure policy arithmetic (mirrors app/pipelines/quality.py)", () => {
  it("computes exact limits below, at and above the threshold", () => {
    expect(rejectionLimit(1000, 500)).toBe(50);
    expect(thresholdExceeded(50, 1000, 500)).toBe(false);
    expect(thresholdExceeded(51, 1000, 500)).toBe(true);
  });
  it("rounds fractional allowances down and handles 0 % and 100 %", () => {
    expect(rejectionLimit(999, 250)).toBe(24); // 24.975
    expect(thresholdExceeded(25, 999, 250)).toBe(true);
    expect(rejectionLimit(1000, 0)).toBe(0);
    expect(thresholdExceeded(1, 1000, 0)).toBe(true);
    expect(rejectionLimit(1000, 10000)).toBe(1000);
    expect(thresholdExceeded(1000, 1000, 10000)).toBe(false);
    expect(rejectionLimit(0, 500)).toBe(0);
    expect(rejectionLimit(9_007_199_254, 9999)).toBe(9_006_298_534); // BigInt, no float drift
  });
  it("parses percentages with at most two decimals", () => {
    expect(parsePercent("5")).toBe(500);
    expect(parsePercent("2.5")).toBe(250);
    expect(parsePercent("0.29")).toBe(29);
    expect(parsePercent("100")).toBe(10000);
    expect(parsePercent("100.01")).toBeNull();
    expect(parsePercent("1.234")).toBeNull();
    expect(parsePercent("-1")).toBeNull();
    expect(parsePercent("abc")).toBeNull();
    expect(percentText(525)).toBe("5.25");
    expect(percentText(510)).toBe("5.1");
    expect(percentText(500)).toBe("5");
  });
  it("builds request bodies only for valid drafts", () => {
    expect(toQualityPolicy(DEFAULT_POLICY)).toEqual({ failure_policy: "reject_and_continue" });
    expect(toQualityPolicy({ mode: "reject_and_warn", percent: "2.5" })).toEqual({
      failure_policy: "reject_and_warn",
      rejection_threshold_percent: 2.5,
    });
    expect(toQualityPolicy({ mode: "reject_and_warn", percent: "x" })).toBeNull();
  });
});

function Harness({ rows, initial }: { rows: number | null; initial: PolicyDraft }) {
  const [value, setValue] = useState(initial);
  return <FailurePolicyFields value={value} onChange={setValue} rows={rows} />;
}

describe("FailurePolicyFields", () => {
  it("shows exact counts for a profiled dataset", () => {
    render(<Harness rows={1000} initial={{ mode: "reject_and_fail_above_threshold", percent: "5" }} />);
    expect(screen.getByText("Permitted rejected rows").nextSibling?.textContent).toBe("50");
    expect(screen.getByText("Failure at").nextSibling?.textContent).toBe("51 rejected rows");
    expect(screen.getByText(/currently profiled dataset/)).toBeTruthy();
    expect(screen.getByText(/not a prediction of invalid rows/)).toBeTruthy();
  });
  it("says No rejection limit instead of a disguised 100 %", async () => {
    render(<Harness rows={1000} initial={DEFAULT_POLICY} />);
    expect(screen.getByText("Configured threshold").nextSibling?.textContent).toBe("No rejection limit");
    expect(screen.queryByLabelText(/Rejection threshold/)).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Pipeline failure policy"), "reject_and_warn");
    expect(screen.getByLabelText(/Rejection threshold/)).toBeTruthy();
    expect(screen.getByText("Warning at").nextSibling?.textContent).toBe("51 rejected rows");
  });
  it("explains runtime counts for schema-only sources", () => {
    render(<Harness rows={null} initial={{ mode: "reject_and_warn", percent: "2.5" }} />);
    expect(screen.getByText("Input records").nextSibling?.textContent).toBe("Unknown until runtime");
    expect(screen.getByText("Permitted rejected rows").nextSibling?.textContent).toBe("Computed at runtime");
    expect(screen.getByText(/computed from each run's input/)).toBeTruthy();
  });
  it("flags invalid thresholds and a 100 % threshold that cannot be exceeded", async () => {
    render(<Harness rows={10} initial={{ mode: "reject_and_warn", percent: "100" }} />);
    expect(screen.getByText("Warning at").nextSibling?.textContent).toBe("Cannot be exceeded");
    const input = screen.getByLabelText(/Rejection threshold/);
    await userEvent.clear(input);
    await userEvent.type(input, "1.234");
    expect(screen.getByText(/at most two decimals/)).toBeTruthy();
  });
});

describe("FailurePolicySection", () => {
  const base: PipelineVersion = {
    id: "v",
    pipeline_id: "p-1",
    version: 2,
    status: "valid",
    requirement: "r",
    revision_instruction: null,
    source_kind: "dataset",
    dataset_id: "d",
    dataset_snapshot: { dataset_id: "d", name: "x", row_count: 1000, columns: [] },
    schema_fingerprint: "f",
    document_ids: [],
    policy_notes: [],
    spec: { spec_version: "1.1", quality: { failure_policy: "reject_and_continue", rejected_rows_output: true } },
    spec_hash: "h",
    findings: [],
    policy_citations: [],
    clarification_questions: [],
    planning: {},
    created_by_user_id: null,
    created_at: "2026-12-01T00:00:00Z",
    failure_policy: {
      mode: "reject_and_continue",
      label: "Reject and continue",
      threshold_basis_points: null,
      rows_basis: 1000,
      rejection_limit: null,
      triggered_at: null,
    },
  };

  it("changes the policy through a deterministic revision", async () => {
    const onRevised = vi.fn();
    api.revisePipeline.mockResolvedValue({ pipeline: {}, version: {} });
    render(<FailurePolicySection version={base} onRevised={onRevised} />);
    await userEvent.click(screen.getByRole("button", { name: "Change policy" }));
    await userEvent.selectOptions(screen.getByLabelText("Pipeline failure policy"), "strict");
    await userEvent.click(screen.getByRole("button", { name: /Save as new version/ }));
    expect(api.revisePipeline).toHaveBeenCalledWith("p-1", {
      base_version: 2,
      failure_policy: { failure_policy: "strict" },
      use_policies: true,
    });
    expect(onRevised).toHaveBeenCalled();
  });

  it("shows a historical spec 1.0 ratio with the backend's legacy counts", () => {
    const legacy: PipelineVersion = {
      ...base,
      spec: { spec_version: "1.0", quality: { max_rejected_ratio: 0.05, rejected_rows_output: true } },
      failure_policy: {
        mode: "legacy_max_ratio",
        label: "Fail above rejected-row ratio (spec 1.0)",
        threshold_basis_points: 500,
        threshold_ratio: 0.05,
        rows_basis: 1000,
        rejection_limit: 50,
        triggered_at: 51,
      },
    };
    render(<FailurePolicySection version={legacy} />);
    const facts = (label: string) => screen.getByText(label).nextElementSibling?.textContent;
    expect(facts("Input records")).toBe("1,000");
    expect(facts("Configured threshold")).toBe("5%");
    expect(facts("Permitted rejected rows")).toBe("50");
    expect(facts("Failure at")).toBe("51 rejected rows");
    expect(screen.queryByText("No rejection limit")).toBeNull();
  });

  it("keeps reject-and-continue without a limit", () => {
    render(<FailurePolicySection version={base} />);
    const facts = (label: string) => screen.getByText(label).nextElementSibling?.textContent;
    expect(facts("Configured threshold")).toBe("No rejection limit");
    expect(facts("Failure at")).toBe("Never (rejection rate)");
  });
});

describe("planning metrics", () => {
  it("formats measured latency without misleading zeros", () => {
    expect(formatDuration(0.42)).toBe("0.42 ms");
    expect(formatDuration(3.456)).toBe("3.5 ms");
    expect(formatDuration(850.4)).toBe("850 ms");
    expect(formatDuration(2400)).toBe("2.40 s");
    expect(formatDuration(65000)).toBe("65.0 s");
    expect(formatDuration(null)).toBe("not measured");
  });
  it("distinguishes zero usage from unreported usage", () => {
    expect(tokenUsage({ inference_calls: 0 })).toBe("0 (no model call)");
    expect(tokenUsage({ inference_calls: 1, prompt_tokens: null })).toBe("not reported by the model");
    expect(tokenUsage({ inference_calls: 1, prompt_tokens: 10, completion_tokens: 5 })).toBe("10 in / 5 out");
  });
});
