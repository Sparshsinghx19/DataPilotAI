import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Alert, LineageEdge, LineageNode, Overview, RetryEligibility, SchedulePreview } from "@/lib/api/operations";

import { AlertsTab } from "./alerts-tab";
import { ExecutionDetail } from "./executions-tab";
import { count, failureLabel, ms, pct, pipelineLabel, rangeFor } from "./format";
import { layout, recenterTarget } from "./lineage-layout";
import { OverviewTab } from "./overview-tab";
import { ScheduleForm } from "./schedule-form";
import { usePolling } from "./use-polling";

const api = vi.hoisted(() => ({
  listAlerts: vi.fn(),
  acknowledgeAlert: vi.fn(),
  resolveAlert: vi.fn(),
  previewSchedule: vi.fn(),
  getOverview: vi.fn(),
  getActivity: vi.fn(),
  getPipelineHealth: vi.fn(),
  getHealth: vi.fn(),
  getRetryEligibility: vi.fn(),
  retryExecution: vi.fn(),
  getExecution: vi.fn(),
}));
vi.mock("@/lib/api/operations", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/operations")>()),
  listAlerts: api.listAlerts,
  acknowledgeAlert: api.acknowledgeAlert,
  resolveAlert: api.resolveAlert,
  previewSchedule: api.previewSchedule,
  getOverview: api.getOverview,
  getActivity: api.getActivity,
  getPipelineHealth: api.getPipelineHealth,
  getHealth: api.getHealth,
  getRetryEligibility: api.getRetryEligibility,
  retryExecution: api.retryExecution,
}));
vi.mock("@/lib/api/executions", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/executions")>()),
  getExecution: api.getExecution,
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/operations",
  useSearchParams: () => new URLSearchParams(),
}));

globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
});

// ------------------------------------------------------------------------------- formatters

describe("format", () => {
  it("renders missing measurements as a dash, never zero", () => {
    expect(ms(null)).toBe("—");
    expect(pct(undefined)).toBe("—");
    expect(count(null)).toBe("—");
    expect(count(0)).toBe("0");
    expect(pct(0)).toBe("0.0%");
  });

  it("formats durations across units", () => {
    expect(ms(250)).toBe("250 ms");
    expect(ms(4_500)).toBe("4.5 s");
    expect(ms(125_000)).toBe("2m 5s");
    expect(ms(2 * 3_600_000 + 60_000)).toBe("2h 1m");
  });

  it("labels known failure codes and falls back to readable text", () => {
    expect(failureLabel("approval_invalid")).toBe("Approval no longer valid");
    expect(failureLabel("something_new")).toBe("something new");
    expect(failureLabel(null)).toBe("—");
  });

  it("builds ranges ending now", () => {
    const now = new Date("2026-12-04T12:00:00Z");
    expect(rangeFor("24h", now)).toEqual({ start: "2026-12-03T12:00:00.000Z", end: "2026-12-04T12:00:00.000Z" });
  });
});

// ---------------------------------------------------------------------------------- lineage

const node = (id: string, extra: Partial<LineageNode> = {}): LineageNode => ({
  id,
  type: id.split(":")[0] as LineageNode["type"],
  label: id,
  status: "available",
  materialized: true,
  created_at: null,
  resource_id: null,
  meta: {},
  ...extra,
});
const edge = (source: string, target: string): LineageEdge => ({ id: `${source}->${target}`, source, target, kind: "input", planned: false });

describe("lineage layout", () => {
  it("places each node one column after its furthest input", () => {
    const nodes = [node("dataset:a"), node("execution:r"), node("dataset:b"), node("version:v")];
    const pos = layout(nodes, [edge("dataset:a", "execution:r"), edge("version:v", "execution:r"), edge("execution:r", "dataset:b")]);
    expect(pos.get("dataset:a")!.x).toBe(0);
    expect(pos.get("version:v")!.x).toBe(0);
    expect(pos.get("execution:r")!.x).toBeGreaterThan(0);
    expect(pos.get("dataset:b")!.x).toBeGreaterThan(pos.get("execution:r")!.x);
  });

  it("stays finite on a malformed cyclic graph", () => {
    const pos = layout([node("dataset:a"), node("execution:b")], [edge("dataset:a", "execution:b"), edge("execution:b", "dataset:a")]);
    expect(pos.size).toBe(2);
  });

  it("re-centres outputs on their run and never on a deleted dataset", () => {
    expect(recenterTarget(node("output:123"))).toEqual({ kind: "execution", id: "123" });
    expect(recenterTarget(node("dataset:x", { status: "deleted" }))).toBeNull();
    expect(recenterTarget(node("version:v1"))).toEqual({ kind: "version", id: "v1" });
  });
});

// ------------------------------------------------------------------------------- polling

function Poller({ load }: { load: (s: AbortSignal) => Promise<number> }) {
  const p = usePolling(load, [], 1_000);
  return <p>value {p.data ?? "none"}</p>;
}

describe("usePolling", () => {
  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
  });

  it("polls while visible and stops while the tab is hidden", async () => {
    vi.useFakeTimers();
    let n = 0;
    const load = vi.fn(async () => ++n);
    render(<Poller load={load} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(load).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(load).toHaveBeenCalledTimes(2);

    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(load).toHaveBeenCalledTimes(2);

    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(load).toHaveBeenCalledTimes(3); // refreshes immediately on return
  });
});

// -------------------------------------------------------------------------------- alerts

const alert = (overrides: Partial<Alert> = {}): Alert => ({
  id: "al-1",
  fingerprint: "execution_failed:p:1",
  category: "execution_failed",
  severity: "critical",
  status: "open",
  title: "Pipeline run failed",
  message: "The approval is no longer valid.",
  remediation: "Re-validate and approve again.",
  pipeline_id: "p-1",
  schedule_id: null,
  execution_id: "e-1",
  dataset_id: null,
  rule_id: null,
  details: {},
  occurrence_count: 3,
  first_seen_at: "2026-12-04T10:00:00Z",
  last_seen_at: "2026-12-04T11:00:00Z",
  acknowledged_at: null,
  acknowledged_by_user_id: null,
  resolved_at: null,
  resolved_by_user_id: null,
  resolution_reason: null,
  ...overrides,
});

describe("AlertsTab", () => {
  it("shows remediation and deduplicated occurrences, and acknowledges", async () => {
    api.listAlerts.mockResolvedValue({ items: [alert()], total: 1, offset: 0, limit: 50 });
    api.acknowledgeAlert.mockResolvedValue(alert({ status: "acknowledged" }));
    const onCounts = vi.fn();
    render(<AlertsTab onCountsChanged={onCounts} />);
    expect(await screen.findByText("Pipeline run failed")).toBeTruthy();
    expect(screen.getByText("3 occurrences")).toBeTruthy();
    expect(screen.getByText("Re-validate and approve again.")).toBeTruthy();
    expect(within(screen.getByRole("listitem")).getByText("Critical")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /acknowledge/i }));
    expect(api.acknowledgeAlert).toHaveBeenCalledWith("al-1");
    await waitFor(() => expect(onCounts).toHaveBeenCalled());
  });

  it("requires a resolution note", async () => {
    api.listAlerts.mockResolvedValue({ items: [alert()], total: 1, offset: 0, limit: 50 });
    api.resolveAlert.mockResolvedValue(alert({ status: "resolved" }));
    render(<AlertsTab />);
    await userEvent.click(await screen.findByRole("button", { name: /^resolve$/i }));
    const submit = screen.getByRole("button", { name: /resolve alert/i });
    expect(submit).toHaveProperty("disabled", true);
    await userEvent.type(screen.getByLabelText("Resolution note"), "Approval renewed");
    await userEvent.click(submit);
    expect(api.resolveAlert).toHaveBeenCalledWith("al-1", "Approval renewed");
  });

  it("says so when there are no open alerts", async () => {
    api.listAlerts.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 50 });
    render(<AlertsTab />);
    expect(await screen.findByText("No open alerts.")).toBeTruthy();
  });
});

// --------------------------------------------------------------------------- schedule form

describe("ScheduleForm", () => {
  it("previews runs, marks those after the approval expires and submits the timing", async () => {
    const preview: SchedulePreview = {
      description: "Daily at 02:00 (Europe/Berlin)",
      cron_expression: "0 2 * * *",
      timezone: "Europe/Berlin",
      approval_expires_at: "2026-12-06T00:00:00Z",
      occurrences: [
        { at: "2026-12-05T01:00:00Z", beyond_approval: false },
        { at: "2026-12-06T01:00:00Z", beyond_approval: true },
      ],
      covered_by_approval: 1,
    };
    api.previewSchedule.mockResolvedValue(preview);
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<ScheduleForm approvalId="ap-1" submitLabel="Create schedule" onSubmit={onSubmit} />);
    expect(await screen.findByText("Daily at 02:00 (Europe/Berlin)")).toBeTruthy();
    expect(screen.getByText(/after the approval expires/)).toBeTruthy();
    expect(screen.getByText(/approvals are never extended automatically/)).toBeTruthy();
    expect(api.previewSchedule.mock.calls[0][0]).toMatchObject({ kind: "daily", time_of_day: "02:00", approval_id: "ap-1" });
    await userEvent.click(screen.getByRole("button", { name: "Create schedule" }));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ misfire_policy: "skip", timing: expect.objectContaining({ kind: "daily", time_of_day: "02:00" }) }),
    );
  });

  it("blocks submission while the timing is invalid", async () => {
    const { ApiError } = await import("@/lib/api/client");
    api.previewSchedule.mockRejectedValue(new ApiError("Runs must be at least 5 minutes apart.", "invalid_schedule", 422));
    render(<ScheduleForm submitLabel="Create schedule" onSubmit={vi.fn()} />);
    expect(await screen.findByText("Runs must be at least 5 minutes apart.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Create schedule" })).toHaveProperty("disabled", true);
  });
});

// -------------------------------------------------------------------------------- overview

const overview = (o: Partial<Overview> = {}): Overview => ({
  range: { start: "2026-11-27T00:00:00Z", end: "2026-12-04T00:00:00Z" },
  total: 2,
  by_status: { succeeded: 1, queued: 1 },
  succeeded: 1,
  succeeded_with_warnings: 0,
  failed: 0,
  cancelled: 0,
  timed_out: 0,
  queued: 1,
  running: 0,
  success_rate: 1,
  success_rate_denominator: 1,
  input_rows: null,
  input_rows_measured_runs: 0,
  output_rows: null,
  rejected_rows: null,
  rejection_rate: null,
  duration_samples: 1,
  duration_median_ms: null,
  duration_p95_ms: null,
  schedules: {},
  alerts: { open: 0, acknowledged: 0, by_severity: {} },
  ...o,
});

describe("OverviewTab", () => {
  it("shows unmeasured values as unavailable instead of zero", async () => {
    api.getOverview.mockResolvedValue(overview());
    api.getActivity.mockResolvedValue({ bucket_seconds: 86_400, points: [], truncated: false });
    api.getPipelineHealth.mockResolvedValue([]);
    api.getHealth.mockResolvedValue({
      checked_at: "2026-12-04T00:00:00Z",
      database: { status: "ok" },
      queue: { status: "ok" },
      worker: { status: "unavailable", last_seen_seconds: null },
      scheduler: { status: "ok", last_seen_seconds: 4 },
      runner: { status: "unknown" },
      workspace: { stale_runs: 0, undispatched_runs: 0, runs_waiting_for_retry: 0 },
    });
    render(<OverviewTab range={{ start: "2026-11-27T00:00:00Z", end: "2026-12-04T00:00:00Z" }} />);
    expect(await screen.findByText("Needs 3 measured runs (1 so far)")).toBeTruthy();
    expect(screen.getByText("No measured rows yet")).toBeTruthy();
    expect(screen.getByText("100.0%")).toBeTruthy();
    expect(screen.getByText("of 1 finished runs (cancelled excluded)")).toBeTruthy();
    expect(await screen.findByText("No runs in this period.")).toBeTruthy();
    expect(await screen.findByText("Unavailable")).toBeTruthy();
  });
});

// ------------------------------------------------------------------------- execution detail

const verdict = (v: Partial<RetryEligibility> = {}): RetryEligibility => ({
  execution_id: "e-1",
  eligible: false,
  category: "deterministic",
  failure_code: "approval_invalid",
  explanation: "",
  reasons: ["The approval is no longer valid. Re-validate if needed and approve again."],
  approval_reasons: [],
  infrastructure_attempts: 1,
  max_infrastructure_attempts: 3,
  attempts: [],
  ...v,
});

const execution = {
  id: "e-1",
  pipeline_id: "p-1",
  version: 2,
  approval_id: "ap-1",
  artifact_id: null,
  dataset_id: "d-1",
  target: "pandas",
  backend: "process",
  status: "failed",
  terminal: true,
  attempts: 1,
  worker_id: null,
  runner_image: null,
  created_at: "2026-12-04T10:00:00Z",
  enqueued_at: null,
  started_at: null,
  heartbeat_at: null,
  finished_at: "2026-12-04T10:00:05Z",
  duration_ms: 5000,
  failure_code: "approval_invalid",
  failure_reason: "The approval was revoked.",
  metrics: { timings: { queue_ms: 100, prepare_ms: 20 } },
  warnings: [],
  has_output: false,
  has_rejected: false,
  output_bytes: null,
  output_sha256: null,
  rejected_bytes: null,
  outputs_purged_at: null,
  saved_dataset_id: null,
};

describe("ExecutionDetail", () => {
  it("explains why a deterministic failure cannot be retried", async () => {
    api.getExecution.mockResolvedValue(execution);
    api.getRetryEligibility.mockResolvedValue(verdict());
    render(<ExecutionDetail id="e-1" onClose={vi.fn()} onRetried={vi.fn()} />);
    expect(await screen.findByText("Deterministic failure")).toBeTruthy();
    expect(screen.getByText(/approve again/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /retry run/i })).toHaveProperty("disabled", true);
    expect(screen.getByText("Approval no longer valid")).toBeTruthy();
    expect(screen.getByText("Waiting in queue")).toBeTruthy();
  });

  it("starts a retry as a new run when eligible", async () => {
    api.getExecution.mockResolvedValue({ ...execution, failure_code: "infrastructure_unavailable" });
    api.getRetryEligibility.mockResolvedValue(
      verdict({ eligible: true, category: "transient", failure_code: "infrastructure_unavailable", reasons: [], explanation: "Infrastructure was unavailable." }),
    );
    api.retryExecution.mockResolvedValue({ ...execution, id: "e-2" });
    const onRetried = vi.fn();
    render(<ExecutionDetail id="e-1" onClose={vi.fn()} onRetried={onRetried} />);
    const button = await screen.findByRole("button", { name: /retry run/i });
    await waitFor(() => expect(button).toHaveProperty("disabled", false));
    await userEvent.click(button);
    expect(api.retryExecution.mock.calls[0][0]).toBe("e-1");
    await waitFor(() => expect(onRetried).toHaveBeenCalledWith("e-2"));
  });
});

describe("pipelineLabel", () => {
  const a = { id: "aaaaaaaa-1111", name: "sales_pipeline", latest_version: 1, created_at: "2026-12-04T10:00:00Z" };
  const b = { id: "bbbbbbbb-2222", name: "sales_pipeline", latest_version: 2, created_at: "2026-12-05T10:00:00Z" };
  const c = { id: "cccccccc-3333", name: "other", latest_version: 1, created_at: "2026-12-05T10:00:00Z" };
  it("keeps unique names short and disambiguates shared names", () => {
    const all = [a, b, c];
    expect(pipelineLabel(c, all)).toBe("other");
    expect(pipelineLabel(a, all)).toMatch(/^sales_pipeline · v1 · .+ · aaaaaaaa$/);
    expect(pipelineLabel(b, all)).toMatch(/^sales_pipeline · v2 · .+ · bbbbbbbb$/);
    expect(pipelineLabel(a, all)).not.toBe(pipelineLabel(b, all));
  });
});
