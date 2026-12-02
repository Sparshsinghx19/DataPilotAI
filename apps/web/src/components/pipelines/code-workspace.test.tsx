import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CodeWorkspace } from "@/components/pipelines/code-workspace";
import type { ArtifactDetail, VersionArtifacts } from "@/lib/api/artifacts";

const api = vi.hoisted(() => ({
  getVersionArtifacts: vi.fn(),
  compileVersion: vi.fn(),
  deleteArtifact: vi.fn(),
  getArtifact: vi.fn(),
  downloadPackage: vi.fn(),
  saveBlob: vi.fn(),
}));
vi.mock("@/lib/api/artifacts", () => api);

function targets(overrides: Partial<VersionArtifacts> = {}): VersionArtifacts {
  return {
    compiler_version: "1.0.0",
    requires_review: false,
    source_kind: "dataset",
    items: [],
    targets: [
      { target: "pandas", label: "Python / pandas", verification: "execution-tested", supported: true, issues: [], artifact_id: null },
      { target: "sql", label: "SQL (PostgreSQL)", verification: "execution-tested", supported: true, issues: [], artifact_id: null },
      {
        target: "pyspark",
        label: "PySpark",
        verification: "compile-only",
        supported: false,
        issues: [{ code: "unsupported_destination", path: "output", message: "Use the sql target." }],
        artifact_id: null,
      },
      { target: "yaml", label: "YAML pipeline definition", verification: "round-trip tested", supported: true, issues: [], artifact_id: null },
    ],
    ...overrides,
  };
}

function artifact(overrides: Partial<ArtifactDetail> = {}): ArtifactDetail {
  return {
    id: "a-1",
    pipeline_id: "p-1",
    version: 2,
    target: "pandas",
    compiler_version: "1.0.0",
    spec_hash: "ab".repeat(32),
    status: "compiled",
    requires_review: false,
    package_sha256: "cd".repeat(32),
    package_bytes: 11147,
    package_available: true,
    created_at: "2026-11-29T10:00:00Z",
    files: [
      { path: "datapilot_runtime.py", language: "python", sha256: "x", bytes: 10, content: "RUNTIME = 1\n" },
      { path: "pipeline.py", language: "python", sha256: "y", bytes: 20, content: "df = rt.select_columns(df, ['<script>'])\n" },
    ],
    warnings: ["Policy compliance is not verified by compilation (M5)."],
    manifest: { runtime: "Python >= 3.11, pandas >= 2.2" },
    ...overrides,
  };
}

describe("CodeWorkspace", () => {
  beforeEach(() => {
    Object.values(api).forEach((fn) => fn.mockReset());
  });

  it("compiles, previews highlighted code safely, copies and downloads the package", async () => {
    const user = userEvent.setup();
    api.getVersionArtifacts.mockResolvedValue(targets());
    api.compileVersion.mockResolvedValue(artifact());
    api.downloadPackage.mockResolvedValue({ blob: new Blob(["zip"]), filename: "x-v2-pandas.zip" });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });

    const { container } = render(<CodeWorkspace pipelineId="p-1" version={2} />);
    expect(await screen.findByRole("tab", { name: /Python \/ pandas/ })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Compile" }));
    expect(api.compileVersion).toHaveBeenCalledWith("p-1", 2, "pandas");
    expect(await screen.findByRole("tab", { name: "pipeline.py" })).toBeTruthy();
    // Generated code is shown as text: the '<script>' literal is escaped, never a DOM node.
    expect(container.querySelector("pre script")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toContain("rt.select_columns(df, ['<script>'])");
    expect(container.querySelector("pre .hljs-string")).not.toBeNull();
    await user.click(screen.getByRole("button", { name: "Copy file" }));
    expect(writeText).toHaveBeenCalledWith("df = rt.select_columns(df, ['<script>'])\n");
    await user.click(screen.getByRole("button", { name: /Download package/ }));
    await waitFor(() => expect(api.saveBlob).toHaveBeenCalled());
    expect(api.saveBlob.mock.calls[0][1]).toBe("x-v2-pandas.zip");
    expect(screen.getByText(/Package ready/)).toBeTruthy();
  });

  it("deletes an artifact after confirmation and allows compiling again", async () => {
    const user = userEvent.setup();
    api.getVersionArtifacts.mockResolvedValue(
      targets({ targets: targets().targets.map((t) => (t.target === "pandas" ? { ...t, artifact_id: "a-1" } : t)) }),
    );
    api.getArtifact.mockResolvedValue(artifact());
    api.deleteArtifact.mockResolvedValue(undefined);
    render(<CodeWorkspace pipelineId="p-1" version={2} />);
    expect(await screen.findByRole("tab", { name: "pipeline.py" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Compile" })).toBeNull(); // already compiled
    await user.click(screen.getByRole("button", { name: /Delete artifact/ }));
    expect(api.deleteArtifact).not.toHaveBeenCalled(); // first click only arms the confirmation
    await user.click(screen.getByRole("button", { name: /Confirm delete/ }));
    expect(api.deleteArtifact).toHaveBeenCalledWith("p-1", "a-1");
    expect(await screen.findByRole("button", { name: "Compile" })).toBeTruthy();
    expect(screen.queryByRole("tab", { name: "pipeline.py" })).toBeNull();
  });

  it("reports a blocked clipboard instead of failing silently", async () => {
    const user = userEvent.setup();
    api.getVersionArtifacts.mockResolvedValue(targets());
    api.compileVersion.mockResolvedValue(artifact());
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
      configurable: true,
    });
    render(<CodeWorkspace pipelineId="p-1" version={2} />);
    await user.click(await screen.findByRole("button", { name: "Compile" }));
    await user.click(await screen.findByRole("button", { name: "Copy file" }));
    expect(await screen.findByText("Copy blocked")).toBeTruthy();
  });

  it("explains unsupported targets and disables compilation", async () => {
    const user = userEvent.setup();
    api.getVersionArtifacts.mockResolvedValue(targets());
    render(<CodeWorkspace pipelineId="p-1" version={2} />);
    await user.click(await screen.findByRole("tab", { name: /PySpark/ }));
    expect(screen.getByText(/Not compilable for this plan/)).toBeTruthy();
    expect(screen.getByText(/Use the sql target\./)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Compile" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("blocks the runnable package for review-required versions", async () => {
    api.getVersionArtifacts.mockResolvedValue(
      targets({
        requires_review: true,
        targets: targets().targets.map((t) => (t.target === "pandas" ? { ...t, artifact_id: "a-1" } : t)),
      }),
    );
    api.getArtifact.mockResolvedValue(artifact({ status: "review_required", requires_review: true, package_available: false }));
    render(<CodeWorkspace pipelineId="p-1" version={2} />);
    expect(await screen.findByText(/the runnable package is not/)).toBeTruthy();
    expect(await screen.findByText(/package blocked/)).toBeTruthy();
    expect((screen.getByRole("button", { name: /Download package/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.compileVersion).not.toHaveBeenCalled(); // existing artifact shown, not recompiled
  });
});
