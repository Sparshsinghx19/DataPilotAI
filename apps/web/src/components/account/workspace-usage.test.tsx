import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { QuotaHint } from "@/components/account/quota-hint";
import { WorkspaceUsageSection } from "@/components/account/workspace-usage";
import { ApiError } from "@/lib/api/client";
import type { WorkspaceUsage } from "@/lib/api/usage";

const usage: WorkspaceUsage = {
  workspace_id: "ws-1",
  storage_bytes: { used: 512 * 1024 * 1024, limit: 1024 * 1024 * 1024 },
  datasets: { used: 3, limit: 100 },
  documents: { used: 200, limit: 200 },
  indexed_chunks: { used: 120, limit: 50000 },
  ingestion_in_progress: { used: 0, limit: 3 },
  ai: {
    requests_today: { used: 4, limit: 500 },
    tokens_this_month: { used: 1234, limit: 2000000 },
    requests_this_month: 9,
    requests_without_token_counts: 2,
    in_flight: { used: 0, limit: 2 },
    day_resets_at: "2026-11-28T00:00:00Z",
    month_resets_at: "2026-12-01T00:00:00Z",
  },
  max_dataset_upload_bytes: 50 * 1024 * 1024,
  max_document_upload_bytes: 25 * 1024 * 1024,
  rate_limits: [{ bucket: "ai", limit: 30, window_seconds: 60 }],
};

vi.mock("@/lib/api/usage", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/usage")>()),
  getWorkspaceUsage: vi.fn(async () => usage),
}));
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ activeWorkspace: { id: "ws-1", name: "Team space" } }),
}));

describe("WorkspaceUsageSection", () => {
  it("renders server-measured meters and the unmetered-token note", async () => {
    render(<WorkspaceUsageSection />);
    expect(await screen.findByText("Workspace usage")).toBeTruthy();
    const documents = await screen.findByRole("meter", { name: "Documents" });
    expect(documents.getAttribute("aria-valuenow")).toBe("200");
    expect(documents.getAttribute("aria-valuemax")).toBe("200");
    expect(screen.getByRole("meter", { name: "AI tokens this month" }).getAttribute("aria-valuenow")).toBe("1234");
    expect(screen.getByText(/2 request\(s\) this month/)).toBeTruthy();
    expect(screen.getByText("30 per minute")).toBeTruthy();
  });
});

describe("QuotaHint", () => {
  it("links to usage only for limit errors", () => {
    const { rerender } = render(
      <QuotaHint error={new ApiError("Limit", "quota_exceeded", 403)} />,
    );
    expect(screen.getByRole("link").getAttribute("href")).toBe("/account#usage");
    rerender(<QuotaHint error={new ApiError("Slow down", "rate_limited", 429)} />);
    expect(screen.getByRole("link")).toBeTruthy();
    rerender(<QuotaHint error={new ApiError("Nope", "document_not_found", 404)} />);
    expect(screen.queryByRole("link")).toBeNull();
  });
});
