import { formatBytes } from "@/lib/formatters";

/** Fallbacks used only until GET /knowledge/status has returned the server's limits. */
export const DEFAULT_SUPPORTED_EXTENSIONS = ["pdf", "md", "markdown", "txt"] as const;

export interface UploadLimits {
  maxUploadBytes: number | null;
  supportedExtensions: readonly string[];
}

export type UploadValidationResult =
  | { ok: true; extension: string }
  | { ok: false; code: "unsupported_file_type" | "file_too_large" | "empty_file"; message: string };

/** Lower-cases and strips leading dots, so ".PDF" and "pdf" compare equal. */
export function normalizeExtension(extension: string): string {
  return extension.trim().replace(/^\.+/, "").toLowerCase();
}

export function fileExtension(filename: string): string {
  const dot = filename.lastIndexOf(".");
  if (dot <= 0 || dot === filename.length - 1) return "";
  return normalizeExtension(filename.slice(dot + 1));
}

/** Value for an `<input type="file" accept>` attribute, e.g. ".pdf,.md,.txt". */
export function acceptAttribute(extensions: readonly string[]): string {
  return extensions.map((ext) => `.${normalizeExtension(ext)}`).join(",");
}

/**
 * Client-side pre-check mirroring the server's rules. The server re-validates everything
 * (including content sniffing), so this only saves a round trip for obvious mistakes.
 */
export function validateUploadFile(
  file: { name: string; size: number },
  limits: UploadLimits,
): UploadValidationResult {
  const allowed = limits.supportedExtensions.map(normalizeExtension);
  const extension = fileExtension(file.name);
  if (!extension || !allowed.includes(extension)) {
    return {
      ok: false,
      code: "unsupported_file_type",
      message: `Unsupported file type. Allowed: ${allowed.map((ext) => `.${ext}`).join(", ")}.`,
    };
  }
  if (file.size === 0) {
    return { ok: false, code: "empty_file", message: "The file is empty." };
  }
  if (limits.maxUploadBytes !== null && file.size > limits.maxUploadBytes) {
    return {
      ok: false,
      code: "file_too_large",
      message: `The file is ${formatBytes(file.size)}; the maximum is ${formatBytes(limits.maxUploadBytes)}.`,
    };
  }
  return { ok: true, extension };
}
