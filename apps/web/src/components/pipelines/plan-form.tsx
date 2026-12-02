"use client";

import { useEffect, useRef, useState } from "react";
import { Database, FileJson, Loader2, ScanSearch, Sparkles } from "lucide-react";

import { ErrorNotice } from "@/components/knowledge/error-notice";
import {
  DEFAULT_POLICY,
  FailurePolicyFields,
  toQualityPolicy,
  type PolicyDraft,
} from "@/components/pipelines/failure-policy";
import {
  ContextDisclosure,
  emptyColumn,
  PolicyNotesEditor,
  ProviderDisclosure,
  readMetadataFile,
  SchemaEditor,
  ValidationErrors,
} from "@/components/pipelines/source-inputs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { listDatasets } from "@/lib/api/datasets";
import { OBJECTIVES, type Objective } from "@/lib/api/intelligence";
import { listDocuments } from "@/lib/api/knowledge";
import type { DocumentResponse } from "@/lib/api/knowledge-types";
import {
  getPlanningProvider,
  planPipeline,
  previewContext,
  type ContextPreview,
  type PlanningProvider,
  type PlanResponse,
  type PolicyNote,
  type SchemaColumnInput,
  type SchemaSourceInput,
  type SourceChoice,
} from "@/lib/api/pipelines";
import type { Dataset } from "@/lib/api/types";
import { formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

const MAX_REQUIREMENT = 4000;

type SourceMode = "dataset" | "schema";
type SchemaMode = "file" | "manual";

export function usePlanningTimer(active: boolean): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!active) return;
    const started = Date.now();
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => {
      window.clearInterval(timer);
      setSeconds(0);
    };
  }, [active]);
  return seconds;
}

export function PlanningProgress({ seconds }: { seconds: number }) {
  return (
    <div role="status" className="bg-muted/40 flex items-start gap-3 rounded-lg border p-3 text-sm">
      <Loader2 className="text-primary mt-0.5 size-4 shrink-0 animate-spin" aria-hidden />
      <div>
        <p className="font-medium">Planning… {seconds}s</p>
        <p className="text-muted-foreground text-xs">
          Inspecting the schema, retrieving policies, generating the plan and validating it. If the
          model&apos;s plan fails validation it is corrected automatically (bounded attempts).
        </p>
      </div>
    </div>
  );
}

function ModeButton({
  active,
  onClick,
  icon: Icon,
  title,
  hint,
}: {
  active: boolean;
  onClick: () => void;
  icon: typeof Database;
  title: string;
  hint: string;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={active}
      onClick={onClick}
      className={cn(
        "flex flex-1 items-start gap-2.5 rounded-lg border p-3 text-left text-sm transition-colors",
        active ? "border-primary bg-primary/5" : "hover:bg-muted/50",
      )}
    >
      <Icon className={cn("mt-0.5 size-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} aria-hidden />
      <span>
        <span className="block font-medium">{title}</span>
        <span className="text-muted-foreground block text-xs">{hint}</span>
      </span>
    </button>
  );
}

export function PlanForm({ onPlanned }: { onPlanned: (result: PlanResponse) => void }) {
  const [datasets, setDatasets] = useState<Dataset[] | null>(null);
  const [documents, setDocuments] = useState<DocumentResponse[]>([]);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [mode, setMode] = useState<SourceMode>("dataset");
  const [schemaMode, setSchemaMode] = useState<SchemaMode>("file");
  const [datasetId, setDatasetId] = useState("");
  const [schemaName, setSchemaName] = useState("");
  const [manualColumns, setManualColumns] = useState<SchemaColumnInput[]>([emptyColumn()]);
  const [fileSchema, setFileSchema] = useState<SchemaSourceInput | null>(null);
  const [fileName, setFileName] = useState("");
  const [selectedDocs, setSelectedDocs] = useState<string[]>([]);
  const [usePolicies, setUsePolicies] = useState(true);
  const [notes, setNotes] = useState<PolicyNote[]>([]);
  const [requirement, setRequirement] = useState("");
  const [objective, setObjective] = useState<Objective | "">("");
  const [target, setTarget] = useState("");
  const [policy, setPolicy] = useState<PolicyDraft>(DEFAULT_POLICY);
  const [preview, setPreview] = useState<ContextPreview | null>(null);
  const [previewError, setPreviewError] = useState<unknown>(null);
  const [previewing, setPreviewing] = useState(false);
  const previewSeq = useRef(0);
  const [provider, setProvider] = useState<PlanningProvider | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const seconds = usePlanningTimer(submitting);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      listDatasets({ limit: 100 }, controller.signal),
      listDocuments({ limit: 100, status: "indexed" }, controller.signal),
    ])
      .then(([ds, docs]) => {
        setDatasets(ds.items);
        setDocuments(docs.items);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setLoadError(err);
      });
    // Provider disclosure is informational; failure to load it must not block the form.
    getPlanningProvider(controller.signal)
      .then(setProvider)
      .catch(() => undefined);
    return () => controller.abort();
  }, []);

  /** Any input change invalidates a previous preview. */
  function changed<T>(setter: (value: T) => void): (value: T) => void {
    return (value) => {
      setter(value);
      previewSeq.current += 1;
      setPreviewing(false);
      setPreview(null);
      setPreviewError(null);
    };
  }

  const filledNotes = notes.filter((n) => n.title.trim() || n.text.trim());

  const common = {
    use_policies: usePolicies,
    document_ids: usePolicies && selectedDocs.length ? selectedDocs : null,
    policy_notes: filledNotes,
  };

  function sourceChoice(): SourceChoice | null {
    if (mode === "dataset") return datasetId ? { ...common, dataset_id: datasetId } : null;
    if (schemaMode === "file") return fileSchema ? { ...common, schema_source: fileSchema } : null;
    const columns = manualColumns.filter((c) => c.name.trim());
    if (!schemaName.trim() || columns.length === 0) return null;
    return {
      ...common,
      schema_source: {
        format: "datapilot.schema.v1",
        name: schemaName.trim(),
        origin: "manual",
        columns: columns.map((c) => ({ ...c, name: c.name.trim() })),
      },
    };
  }

  /** Returns false when the server rejected the source. */
  async function runPreview(choice: SourceChoice | null): Promise<boolean> {
    if (!choice) return false;
    const seq = ++previewSeq.current;
    setPreviewing(true);
    setPreviewError(null);
    try {
      const text = requirement.trim();
      const result = await previewContext(text ? { ...choice, requirement: text } : choice);
      if (seq === previewSeq.current) setPreview(result);
      return true;
    } catch (err) {
      if (seq !== previewSeq.current) return false;
      setPreview(null);
      setPreviewError(err);
      return false;
    } finally {
      if (seq === previewSeq.current) setPreviewing(false);
    }
  }

  async function loadFile(file: File | undefined) {
    previewSeq.current += 1;
    setPreview(null);
    setPreviewError(null);
    setFileSchema(null);
    setFileName(file?.name ?? "");
    if (!file) return;
    try {
      const schema = await readMetadataFile(file);
      // Validate immediately on the server (strict model); a rejected file is not kept, so it
      // cannot be submitted for planning.
      if (await runPreview({ ...common, schema_source: schema })) setFileSchema(schema);
    } catch (err) {
      setPreviewError(err);
    }
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const choice = sourceChoice();
    const failurePolicy = toQualityPolicy(policy);
    if (!choice || !requirement.trim() || !failurePolicy) return;
    setSubmitting(true);
    setError(null);
    try {
      onPlanned(
        await planPipeline({
          ...choice,
          requirement: requirement.trim(),
          ...(objective ? { objective } : {}),
          ...(objective === "ml_features" && target ? { target_column: target } : {}),
          failure_policy: failurePolicy,
        }),
      );
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  const toggleDoc = (id: string, checked: boolean) =>
    changed(setSelectedDocs)(checked ? [...selectedDocs, id] : selectedDocs.filter((d) => d !== id));

  if (loadError) return <ErrorNotice error={loadError} fallback="Could not load datasets." />;

  const choice = sourceChoice();

  return (
    <Card>
      <CardHeader>
        <CardTitle>New pipeline plan</CardTitle>
        <CardDescription>
          Describe the outcome in plain language. The plan uses only allowlisted operations and the
          columns of the selected source. Raw records are never sent to the model.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form className="space-y-5" onSubmit={submit}>
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">Planning source</legend>
            <div role="radiogroup" aria-label="Planning source" className="flex flex-col gap-2 sm:flex-row">
              <ModeButton
                active={mode === "dataset"}
                onClick={() => changed(setMode)("dataset")}
                icon={Database}
                title="Registered dataset"
                hint="An uploaded CSV; its profiled schema is used."
              />
              <ModeButton
                active={mode === "schema"}
                onClick={() => changed(setMode)("schema")}
                icon={FileJson}
                title="Schema only"
                hint="Metadata file or manual schema. No data upload."
              />
            </div>
          </fieldset>

          {mode === "dataset" ? (
            <div className="space-y-1.5">
              <Label htmlFor="plan-dataset">Source dataset</Label>
              {datasets === null ? (
                <p className="text-muted-foreground text-sm">Loading datasets…</p>
              ) : datasets.length === 0 ? (
                <p className="text-muted-foreground text-sm">
                  No datasets yet. Upload a CSV on the Datasets page, or plan from a schema only.
                </p>
              ) : (
                <select
                  id="plan-dataset"
                  value={datasetId}
                  onChange={(e) => {
                    changed(setDatasetId)(e.target.value);
                    // Schema inspection: show the profiled schema and the exact model context.
                    if (e.target.value) void runPreview({ ...common, dataset_id: e.target.value });
                  }}
                  required
                  className="border-input bg-background focus-visible:ring-ring/50 h-9 w-full rounded-md border px-3 text-sm outline-none focus-visible:ring-3"
                >
                  <option value="">Select a dataset…</option>
                  {datasets.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name} ({formatNumber(d.row_count ?? 0)} rows)
                    </option>
                  ))}
                </select>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              <div className="flex gap-1 text-xs" role="tablist" aria-label="Schema input">
                {(["file", "manual"] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    role="tab"
                    aria-selected={schemaMode === m}
                    onClick={() => changed(setSchemaMode)(m)}
                    className={cn(
                      "rounded-md border px-2.5 py-1",
                      schemaMode === m ? "bg-muted font-medium" : "text-muted-foreground hover:bg-muted/50",
                    )}
                  >
                    {m === "file" ? "Metadata file" : "Define manually"}
                  </button>
                ))}
              </div>
              {schemaMode === "file" ? (
                <div className="space-y-1.5">
                  <Label htmlFor="plan-metadata-file">Metadata file (datapilot.schema.v1 JSON, max 1 MB)</Label>
                  <Input
                    id="plan-metadata-file"
                    type="file"
                    accept="application/json,.json"
                    onChange={(e) => void loadFile(e.target.files?.[0])}
                  />
                  <p className="text-muted-foreground text-xs">
                    Column names, types, nullability and optional aggregate statistics (null %, distinct
                    count; min/max/mean for numeric and date columns). Sample values and records are
                    rejected. The file is read in your browser; only its validated metadata is sent.
                  </p>
                  {fileName && fileSchema ? (
                    <p className="text-xs">
                      Loaded <strong>{fileName}</strong> · {fileSchema.columns?.length ?? 0} columns
                    </p>
                  ) : null}
                </div>
              ) : (
                <div className="space-y-2">
                  <div className="space-y-1.5">
                    <Label htmlFor="plan-schema-name">Source name</Label>
                    <Input
                      id="plan-schema-name"
                      value={schemaName}
                      maxLength={120}
                      onChange={(e) => changed(setSchemaName)(e.target.value)}
                      placeholder="orders_export"
                    />
                  </div>
                  <SchemaEditor columns={manualColumns} onChange={changed(setManualColumns)} />
                </div>
              )}
            </div>
          )}

          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">Enterprise policies</legend>
            <label className="flex items-center gap-2 text-sm">
              <Checkbox checked={usePolicies} onCheckedChange={(v) => changed(setUsePolicies)(v === true)} />
              Ground the plan in indexed knowledge documents
            </label>
            {usePolicies ? (
              documents.length === 0 ? (
                <p className="text-muted-foreground pl-6 text-xs">No indexed documents in this workspace.</p>
              ) : (
                <div className="space-y-1 pl-6">
                  <p className="text-muted-foreground text-xs">
                    Optional: limit retrieval to specific documents (default: all indexed).
                  </p>
                  {documents.map((doc) => (
                    <label key={doc.id} className="flex items-center gap-2 text-sm">
                      <Checkbox
                        checked={selectedDocs.includes(doc.id)}
                        onCheckedChange={(v) => toggleDoc(doc.id, v === true)}
                      />
                      <span className="truncate">{doc.name}</span>
                    </label>
                  ))}
                </div>
              )
            ) : null}
            <div className="space-y-1.5 pt-1">
              <p className="text-muted-foreground text-xs">
                Policy notes: paste specific policy requirements without uploading documents. They are
                treated as untrusted reference text and cited as P1, P2, …
              </p>
              <PolicyNotesEditor notes={notes} onChange={changed(setNotes)} />
            </div>
          </fieldset>

          <div className="space-y-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!choice || previewing}
              onClick={() => void runPreview(choice)}
            >
              {previewing ? (
                <Loader2 className="size-3.5 animate-spin" aria-hidden />
              ) : (
                <ScanSearch className="size-3.5" aria-hidden />
              )}
              Check source and preview model context
            </Button>
            {previewError ? <ValidationErrors error={previewError} fallback="The source is invalid." /> : null}
            {preview ? (
              <div className="space-y-2">
                <div className="max-h-48 overflow-auto rounded-md border">
                  <table className="w-full text-xs">
                    <caption className="sr-only">Schema of {preview.name}</caption>
                    <thead className="bg-muted/50 text-muted-foreground sticky top-0 text-left">
                      <tr>
                        <th className="px-3 py-1.5 font-medium">Column</th>
                        <th className="px-3 py-1.5 font-medium">Type</th>
                        <th className="px-3 py-1.5 font-medium">Nullable</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.columns.map((c) => (
                        <tr key={c.name} className="border-t">
                          <td className="px-3 py-1.5 font-mono">{c.name}</td>
                          <td className="px-3 py-1.5">{c.type}</td>
                          <td className="px-3 py-1.5">{c.nullable ? "yes" : "no"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <ContextDisclosure preview={preview} />
              </div>
            ) : null}
          </div>

          <div className="space-y-1.5">
            <div className="flex items-baseline justify-between">
              <Label htmlFor="plan-requirement">Requirement</Label>
              <span className="text-muted-foreground text-xs tabular-nums">
                {requirement.length}/{MAX_REQUIREMENT}
              </span>
            </div>
            <Textarea
              id="plan-requirement"
              rows={4}
              maxLength={MAX_REQUIREMENT}
              value={requirement}
              onChange={(e) => changed(setRequirement)(e.target.value)}
              placeholder="e.g. Clean the orders dataset per our data quality standard: remove duplicate orders, reject negative amounts and keep only valid countries."
              required
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="plan-objective">Business objective</Label>
              <select
                id="plan-objective"
                value={objective}
                onChange={(e) => setObjective(e.target.value as Objective | "")}
                className="border-input bg-background focus-visible:ring-ring/50 h-9 w-full rounded-md border px-3 text-sm outline-none focus-visible:ring-3"
              >
                <option value="">Infer from the requirement</option>
                {OBJECTIVES.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
              <p className="text-muted-foreground text-xs">
                Shapes the data recommendations (e.g. identifiers are keys for reporting but leakage risks for ML).
              </p>
            </div>
            {objective === "ml_features" ? (
              <div className="space-y-1.5">
                <Label htmlFor="plan-target">Prediction target (optional)</Label>
                {preview?.columns.length ? (
                  <select
                    id="plan-target"
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                    className="border-input bg-background focus-visible:ring-ring/50 h-9 w-full rounded-md border px-3 text-sm outline-none focus-visible:ring-3"
                  >
                    <option value="">None</option>
                    {preview.columns.map((c) => (
                      <option key={c.name} value={c.name}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                ) : (
                  <Input id="plan-target" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="Column name" />
                )}
                <p className="text-muted-foreground text-xs">Used to flag columns that may leak the target.</p>
              </div>
            ) : null}
          </div>

          <FailurePolicyFields
            value={policy}
            onChange={setPolicy}
            rows={mode === "dataset" ? (datasets?.find((d) => d.id === datasetId)?.row_count ?? null) : null}
          />

          <ProviderDisclosure provider={provider} />
          {submitting ? <PlanningProgress seconds={seconds} /> : null}
          {error ? <ValidationErrors error={error} fallback="Planning failed." /> : null}

          <div className="flex items-center justify-between gap-3">
            <Badge variant="outline" className="text-xs">
              Uses AI quota
            </Badge>
            <Button type="submit" disabled={submitting || !choice || !requirement.trim() || !toQualityPolicy(policy)}>
              {submitting ? (
                <Loader2 className="size-4 animate-spin" aria-hidden />
              ) : (
                <Sparkles className="size-4" aria-hidden />
              )}
              Generate plan
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
