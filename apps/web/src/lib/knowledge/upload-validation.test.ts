import { describe, expect, it } from "vitest";

import {
  acceptAttribute,
  fileExtension,
  validateUploadFile,
} from "@/lib/knowledge/upload-validation";

const limits = { maxUploadBytes: 1024, supportedExtensions: [".pdf", "md", "markdown", "TXT"] };

describe("fileExtension", () => {
  it("extracts and lower-cases the last extension", () => {
    expect(fileExtension("Guide.PDF")).toBe("pdf");
    expect(fileExtension("archive.tar.md")).toBe("md");
    expect(fileExtension("README")).toBe("");
    expect(fileExtension(".env")).toBe("");
    expect(fileExtension("trailing.")).toBe("");
  });
});

describe("acceptAttribute", () => {
  it("normalises extensions for the file input", () => {
    expect(acceptAttribute(limits.supportedExtensions)).toBe(".pdf,.md,.markdown,.txt");
  });
});

describe("validateUploadFile", () => {
  it("accepts supported files within the limit", () => {
    expect(validateUploadFile({ name: "notes.Markdown", size: 10 }, limits)).toEqual({
      ok: true,
      extension: "markdown",
    });
    expect(validateUploadFile({ name: "max.txt", size: 1024 }, limits).ok).toBe(true);
  });

  it("rejects unsupported or missing extensions", () => {
    for (const name of ["data.csv", "script.pdf.exe", "noext"]) {
      const result = validateUploadFile({ name, size: 10 }, limits);
      expect(result.ok).toBe(false);
      if (!result.ok) expect(result.code).toBe("unsupported_file_type");
    }
  });

  it("rejects empty files", () => {
    const result = validateUploadFile({ name: "a.pdf", size: 0 }, limits);
    expect(result).toMatchObject({ ok: false, code: "empty_file" });
  });

  it("rejects files over the server limit", () => {
    const result = validateUploadFile({ name: "a.pdf", size: 1025 }, limits);
    expect(result).toMatchObject({ ok: false, code: "file_too_large" });
  });

  it("skips the size check when the limit is unknown", () => {
    const result = validateUploadFile(
      { name: "a.pdf", size: 10 ** 12 },
      { maxUploadBytes: null, supportedExtensions: ["pdf"] },
    );
    expect(result.ok).toBe(true);
  });
});
