"use client";

import { useEffect, useState } from "react";
import hljs from "highlight.js/lib/core";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import sql from "highlight.js/lib/languages/sql";
import yaml from "highlight.js/lib/languages/yaml";
import { AlertTriangle, Check, Code2, Copy, Download, FileCode2, Loader2, Lock, PackageCheck, Trash2 } from "lucide-react";

import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  compileVersion,
  deleteArtifact,
  downloadPackage,
  getArtifact,
  getVersionArtifacts,
  saveBlob,
  type ArtifactDetail,
  type CompileTarget,
  type VersionArtifacts,
} from "@/lib/api/artifacts";
import { formatDate } from "@/lib/formatters";
import { cn } from "@/lib/utils";

hljs.registerLanguage("python", python);
hljs.registerLanguage("sql", sql);
hljs.registerLanguage("yaml", yaml);
hljs.registerLanguage("json", json);
hljs.registerLanguage("markdown", markdown);

/** highlight.js escapes the source it receives, so the returned HTML only contains its spans. */
function highlighted(code: string, language: string): string {
  return hljs.getLanguage(language) ? hljs.highlight(code, { language }).value : hljs.highlightAuto(code).value;
}

function formatBytes(n: number): string {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

/**
 * Compiles a valid plan version to portable code (pandas, PostgreSQL, PySpark, YAML) through the
 * deterministic compiler API, previews the generated files and downloads the package.
 */
export function CodeWorkspace({ pipelineId, version }: { pipelineId: string; version: number }) {
  const [info, setInfo] = useState<VersionArtifacts | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [target, setTarget] = useState<CompileTarget>("pandas");
  const [artifact, setArtifact] = useState<ArtifactDetail | null>(null);
  const [file, setFile] = useState<string | null>(null);
  const [busy, setBusy] = useState<"compile" | "download" | "delete" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [copied, setCopied] = useState<"ok" | "failed" | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    getVersionArtifacts(pipelineId, version, controller.signal)
      .then(setInfo)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setLoadError(err);
      });
    return () => controller.abort();
  }, [pipelineId, version]);

  const support = info?.targets.find((t) => t.target === target);
  const loadedId = artifact?.id ?? null;

  useEffect(() => {
    // Show an existing artifact for the selected target without recompiling.
    if (!support?.artifact_id || support.artifact_id === loadedId) return;
    const controller = new AbortController();
    getArtifact(pipelineId, support.artifact_id, controller.signal)
      .then((detail) => {
        setArtifact(detail);
        setFile(detail.files.find((f) => !f.path.startsWith("datapilot"))?.path ?? detail.files[0]?.path ?? null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      });
    return () => controller.abort();
  }, [pipelineId, support?.artifact_id, loadedId]);

  const shown = artifact?.target === target ? artifact : null;
  const current = shown?.files.find((f) => f.path === file) ?? shown?.files[0];
  const html = current?.content ? highlighted(current.content, current.language) : "";

  async function compile() {
    setBusy("compile");
    setError(null);
    try {
      const detail = await compileVersion(pipelineId, version, target);
      setArtifact(detail);
      setFile(detail.files.find((f) => !f.path.startsWith("datapilot"))?.path ?? detail.files[0]?.path ?? null);
      setInfo((prev) =>
        prev ? { ...prev, targets: prev.targets.map((t) => (t.target === target ? { ...t, artifact_id: detail.id } : t)) } : prev,
      );
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function download() {
    if (!shown) return;
    setBusy("download");
    setError(null);
    try {
      const { blob, filename } = await downloadPackage(pipelineId, shown.id);
      saveBlob(blob, filename);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function remove() {
    if (!shown) return;
    if (!confirmDelete) {
      setConfirmDelete(true);
      return;
    }
    setBusy("delete");
    setError(null);
    try {
      await deleteArtifact(pipelineId, shown.id);
      setArtifact(null);
      setFile(null);
      setInfo((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.filter((i) => i.id !== shown.id),
              targets: prev.targets.map((t) => (t.artifact_id === shown.id ? { ...t, artifact_id: null } : t)),
            }
          : prev,
      );
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
      setConfirmDelete(false);
    }
  }

  async function copy() {
    if (!current?.content) return;
    try {
      await navigator.clipboard.writeText(current.content);
      setCopied("ok");
    } catch {
      setCopied("failed"); // clipboard permission denied or insecure context
    }
    setTimeout(() => setCopied(null), 1500);
  }

  if (loadError) return <ErrorNotice error={loadError} fallback="Could not load compilation targets." />;

  return (
    <Card aria-label="Code generation">
      <CardHeader className="gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <Code2 className="size-4" aria-hidden /> Code generation
          </CardTitle>
          {info ? (
            <span className="text-muted-foreground text-xs">
              Deterministic compiler {info.compiler_version} · no model calls · no data access
            </span>
          ) : null}
        </div>
        <CardDescription>
          Compiles version {version} into portable code with provenance. Packages contain no credentials
          or internal paths; inputs and outputs are bound at run time.
        </CardDescription>
        {info?.requires_review ? (
          <div role="alert" className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300">
            <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span>
              This version requires human review. Code can be inspected, but the runnable package is not
              released and the generated code refuses to run.
            </span>
          </div>
        ) : null}
      </CardHeader>
      <CardContent className="space-y-4">
        <div role="tablist" aria-label="Compilation target" className="flex flex-wrap gap-1.5">
          {(info?.targets ?? []).map((t) => (
            <button
              key={t.target}
              type="button"
              role="tab"
              aria-selected={target === t.target}
              onClick={() => {
                setTarget(t.target);
                setError(null);
                setConfirmDelete(false);
              }}
              className={cn(
                "flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm",
                target === t.target ? "border-primary bg-primary/5 font-medium" : "hover:bg-muted/50",
                !t.supported && "text-muted-foreground",
              )}
            >
              {t.label}
              {!t.supported ? <AlertTriangle className="size-3.5 text-amber-600" aria-label="not supported for this plan" /> : null}
              {t.artifact_id ? <Check className="size-3.5 text-emerald-600" aria-label="compiled" /> : null}
            </button>
          ))}
          {info === null ? <span className="text-muted-foreground text-sm">Loading targets…</span> : null}
        </div>

        {support ? (
          <div className="bg-muted/30 rounded-md border p-3 text-xs">
            <p>
              <span className="font-medium">Verification:</span> {support.verification}
            </p>
            {!support.supported ? (
              <div className="mt-2 space-y-1">
                <p className="font-medium text-amber-700 dark:text-amber-400">Not compilable for this plan:</p>
                <ul className="list-disc space-y-0.5 pl-4">
                  {support.issues.map((i, n) => (
                    <li key={n}>
                      <code>{i.path}</code>: {i.message}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}

        {error ? <ErrorNotice error={error} fallback="Compilation failed." /> : null}

        <div className="flex flex-wrap items-center gap-2">
          {shown ? null : (
            <Button onClick={() => void compile()} disabled={!support?.supported || busy !== null}>
              {busy === "compile" ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <FileCode2 className="size-4" aria-hidden />}
              Compile
            </Button>
          )}
          <Button
            variant="outline"
            onClick={() => void download()}
            disabled={!shown || !shown.package_available || busy !== null}
            title={shown && !shown.package_available ? "Blocked: this version requires review" : undefined}
          >
            {busy === "download" ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Download className="size-4" aria-hidden />}
            Download package
          </Button>
          {shown ? (
            <Button
              variant={confirmDelete ? "destructive" : "ghost"}
              onClick={() => void remove()}
              onBlur={() => setConfirmDelete(false)}
              disabled={busy !== null}
              title="Deletes the stored package and frees workspace quota. The plan version is kept and can be compiled again."
            >
              {busy === "delete" ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Trash2 className="size-4" aria-hidden />}
              {confirmDelete ? "Confirm delete" : "Delete artifact"}
            </Button>
          ) : null}
          {shown ? (
            <Badge variant={shown.requires_review ? "outline" : "secondary"}>
              {shown.requires_review ? "Review required · package blocked" : <><PackageCheck className="size-3" aria-hidden /> Package ready</>}
            </Badge>
          ) : null}
        </div>

        {shown ? (
          <div className="space-y-3">
            <dl className="text-muted-foreground grid gap-x-4 gap-y-1 text-xs sm:grid-cols-2">
              <div>
                <dt className="inline font-medium">Version:</dt> <dd className="inline">v{shown.version}</dd>
              </div>
              <div className="min-w-0">
                <dt className="inline font-medium">Spec sha256:</dt>{" "}
                <dd className="inline font-mono break-all">{shown.spec_hash.slice(0, 16)}…</dd>
              </div>
              <div>
                <dt className="inline font-medium">Compiled:</dt> <dd className="inline">{formatDate(shown.created_at)}</dd>
              </div>
              <div>
                <dt className="inline font-medium">Package:</dt>{" "}
                <dd className="inline">{formatBytes(shown.package_bytes)} · sha256 <span className="font-mono">{shown.package_sha256.slice(0, 12)}…</span></dd>
              </div>
              {shown.manifest.runtime ? (
                <div className="sm:col-span-2">
                  <dt className="inline font-medium">Runtime:</dt> <dd className="inline">{shown.manifest.runtime}</dd>
                </div>
              ) : null}
            </dl>

            <div className="overflow-hidden rounded-md border">
              <div className="bg-muted/40 flex flex-wrap items-center justify-between gap-2 border-b px-2 py-1.5">
                <div role="tablist" aria-label="Generated files" className="flex flex-wrap gap-1">
                  {shown.files.map((f) => (
                    <button
                      key={f.path}
                      type="button"
                      role="tab"
                      aria-selected={current?.path === f.path}
                      onClick={() => setFile(f.path)}
                      className={cn(
                        "rounded px-2 py-0.5 font-mono text-xs",
                        current?.path === f.path ? "bg-background shadow-sm" : "text-muted-foreground hover:bg-background/60",
                      )}
                    >
                      {f.path}
                    </button>
                  ))}
                </div>
                <div className="flex gap-1">
                  <Button size="sm" variant="ghost" onClick={() => void copy()} disabled={!current?.content} aria-label="Copy file">
                    {copied === "ok" ? <Check className="size-3.5" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
                    {copied === "ok" ? "Copied" : copied === "failed" ? "Copy blocked" : "Copy"}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={!current?.content}
                    onClick={() => current?.content && saveBlob(new Blob([current.content], { type: "text/plain" }), current.path)}
                    aria-label="Download file"
                  >
                    <Download className="size-3.5" aria-hidden /> File
                  </Button>
                </div>
              </div>
              <pre className="hljs max-h-[32rem] overflow-auto p-3 text-xs leading-relaxed" aria-label={`${current?.path ?? ""} source`}>
                {/* highlight.js escapes the source; the HTML only adds its token spans */}
                <code dangerouslySetInnerHTML={{ __html: html }} />
              </pre>
            </div>

            <div className="space-y-1">
              <p className="text-muted-foreground text-xs font-medium tracking-wide uppercase">Warnings and limitations</p>
              <ul className="list-disc space-y-1 pl-5 text-xs">
                {shown.warnings.map((w) => (
                  <li key={w} className={w.startsWith("REVIEW") ? "font-medium text-amber-700 dark:text-amber-400" : undefined}>
                    {w}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        ) : support?.supported ? (
          <p className="text-muted-foreground text-sm">Not compiled yet for this target.</p>
        ) : null}
      </CardContent>
    </Card>
  );
}
