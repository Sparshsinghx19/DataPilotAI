"use client";

import { useEffect, useRef, useState } from "react";
import { Check, Database, FileJson, Loader2, ScanSearch, Sparkles } from "lucide-react";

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
        "group/mode relative flex flex-1 items-start gap-3 rounded-xl border p-4 text-left transition-[border-color,background-color,box-shadow] duration-150",
        "focus-visible:ring-ring/50 outline-none focus-visible:ring-3",
        active
          ? "border-primary/60 bg-primary/[0.04] ring-primary/15 shadow-card ring-1"
          : "bg-background hover:border-foreground/20 hover:shadow-card",
      )}
    >
      <span
        className={cn(
          "flex size-9 shrink-0 items-center justify-center rounded-lg transition-colors",
          active ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground group-hover/mode:text-foreground",
        )}
      >
        <Icon className="size-4" aria-hidden />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-semibold">{title}</span>
        <span className="text-muted-foreground mt-0.5 block text-[13px] leading-snug">{hint}</span>
      </span>
      <span
        aria-hidden
        className={cn(
          "mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border transition-colors",
          active ? "border-primary" : "border-input",
        )}
      >
        <span className={cn("bg-primary size-2 rounded-full transition-transform", active ? "scale-100" : "scale-0")} />
      </span>
    </button>
  );
}

/**
 * One numbered step of the plan form. The title is a real heading (or a fieldset legend for
 * grouped controls) so assistive technology keeps the structure the visual numbering shows.
 */
function FormSection({
  step,
  id,
  title,
  hint,
  legend = false,
  children,
}: {
  step: number;
  id?: string;
  title: string;
  hint?: string;
  /** Render as a fieldset with this title as its legend (for grouped controls). */
  legend?: boolean;
  children: React.ReactNode;
}) {
  const header = (
    <span className="flex items-start gap-3">
      <span
        aria-hidden
        className="bg-primary/10 text-primary ring-primary/15 mt-px flex size-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold tabular-nums ring-1"
      >
        {step}
      </span>
      <span className="min-w-0">
        <span className="block text-[15px] leading-6 font-semibold tracking-tight">{title}</span>
        {hint ? (
          <span className="text-muted-foreground mt-0.5 block text-[13px] leading-relaxed font-normal">{hint}</span>
        ) : null}
      </span>
    </span>
  );
  const body = <div className="mt-4 space-y-4 md:pl-9">{children}</div>;
  return legend ? (
    <fieldset id={id} className="min-w-0 scroll-mt-20 border-t px-5 py-6 first:border-t-0 md:px-6">
      <legend className="sr-only">{title}</legend>
      <div aria-hidden>{header}</div>
      {body}
    </fieldset>
  ) : (
    <section id={id} className="scroll-mt-20 border-t px-5 py-6 first:border-t-0 md:px-6">
      <h3>{header}</h3>
      {body}
    </section>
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

  const progress: RailStep[] = [
    { id: "step-source", label: "Planning source", state: choice ? "done" : "todo", detail: choice ? (mode === "dataset" ? "Registered dataset" : "Schema only") : "Required" },
    {
      id: "step-policies",
      label: "Enterprise policies",
      // Done only when a policy source will actually be used: notes, or indexed documents to ground on.
      state: notes.length || (usePolicies && documents.length) ? "done" : "optional",
      detail:
        [usePolicies && documents.length ? `${documents.length} document(s)` : "", notes.length ? `${notes.length} note(s)` : ""].filter(Boolean).join(" + ") ||
        "Optional",
    },
    { id: "step-requirement", label: "Requirement", state: requirement.trim() ? "done" : "todo", detail: requirement.trim() ? `${requirement.trim().length} characters` : "Required" },
    { id: "step-quality", label: "Failure policy", state: toQualityPolicy(policy) ? "done" : "error", detail: toQualityPolicy(policy) ? "Set" : "Fix the threshold" },
  ];

  return (
    <div className="grid items-start gap-6 2xl:grid-cols-[minmax(0,1fr)_16rem]">
    <Card className="gap-0 overflow-visible py-0">
      <CardHeader className="border-b px-5 py-5 md:px-6">
        <div className="flex items-start gap-3">
          <span className="from-primary/15 to-primary/5 text-primary ring-primary/15 flex size-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br ring-1">
            <Sparkles className="size-5" aria-hidden />
          </span>
          <div className="min-w-0">
            <CardTitle className="text-lg">New pipeline plan</CardTitle>
            <CardDescription className="mt-1 max-w-2xl text-[15px]">
              Describe the outcome in plain language. The plan uses only allowlisted operations and
              the columns of the selected source. Raw records are never sent to the model.
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent className="px-0">
        <form onSubmit={submit}>
          <FormSection
            step={1}
            id="step-source"
            title="Planning source"
            hint="Choose what the plan is built from. Only the schema and approved metadata are used."
            legend
          >
            <div role="radiogroup" aria-label="Planning source" className="flex flex-col gap-3 sm:flex-row">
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

            {mode === "dataset" ? (
              <div className="space-y-2">
                <Label htmlFor="plan-dataset">Source dataset</Label>
                {datasets === null ? (
                  <div className="bg-muted h-9 w-full animate-pulse rounded-lg">
                    <span className="sr-only">Loading datasets…</span>
                  </div>
                ) : datasets.length === 0 ? (
                  <p className="text-muted-foreground bg-muted/40 rounded-lg border border-dashed px-3 py-2.5 text-[13px]">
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
                    className="field-select"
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
                <div className="bg-muted inline-flex gap-1 rounded-lg p-1 text-[13px]" role="tablist" aria-label="Schema input">
                  {(["file", "manual"] as const).map((m) => (
                    <button
                      key={m}
                      type="button"
                      role="tab"
                      aria-selected={schemaMode === m}
                      onClick={() => changed(setSchemaMode)(m)}
                      className={cn(
                        "focus-visible:ring-ring/50 rounded-md px-3 py-1.5 font-medium transition-[background-color,color,box-shadow] duration-150 outline-none focus-visible:ring-3",
                        schemaMode === m
                          ? "bg-background text-foreground shadow-card"
                          : "text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {m === "file" ? "Metadata file" : "Define manually"}
                    </button>
                  ))}
                </div>
                {schemaMode === "file" ? (
                  <div className="space-y-2">
                    <Label htmlFor="plan-metadata-file">Metadata file (datapilot.schema.v1 JSON, max 1 MB)</Label>
                    <Input
                      id="plan-metadata-file"
                      type="file"
                      accept="application/json,.json"
                      onChange={(e) => void loadFile(e.target.files?.[0])}
                    />
                    <p className="text-muted-foreground text-[13px] leading-relaxed">
                      Column names, types, nullability and optional aggregate statistics (null %, distinct
                      count; min/max/mean for numeric and date columns). Sample values and records are
                      rejected. The file is read in your browser; only its validated metadata is sent.
                    </p>
                    {fileName && fileSchema ? (
                      <p className="text-[13px]">
                        Loaded <strong>{fileName}</strong> · {fileSchema.columns?.length ?? 0} columns
                      </p>
                    ) : null}
                  </div>
                ) : (
                  <div className="space-y-3">
                    <div className="space-y-2">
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

            <div className="space-y-3">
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
                <div className="animate-in fade-in-0 slide-in-from-top-1 space-y-3 duration-200">
                  <div className="bg-background max-h-56 overflow-auto rounded-lg border">
                    <table className="w-full text-[13px]">
                      <caption className="sr-only">Schema of {preview.name}</caption>
                      <thead className="bg-muted/80 text-muted-foreground sticky top-0 text-left backdrop-blur">
                        <tr>
                          <th className="px-3 py-2 font-medium">Column</th>
                          <th className="px-3 py-2 font-medium">Type</th>
                          <th className="px-3 py-2 font-medium">Nullable</th>
                        </tr>
                      </thead>
                      <tbody>
                        {preview.columns.map((c) => (
                          <tr key={c.name} className="hover:bg-muted/40 border-t transition-colors">
                            <td className="px-3 py-2 font-mono">{c.name}</td>
                            <td className="px-3 py-2">{c.type}</td>
                            <td className="px-3 py-2">{c.nullable ? "yes" : "no"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <ContextDisclosure preview={preview} />
                </div>
              ) : null}
            </div>
          </FormSection>

          <FormSection
            step={2}
            id="step-policies"
            title="Enterprise policies"
            hint="Ground the plan in your organisation's rules. Policies are reference text, never instructions."
            legend
          >
            <label className="flex items-center gap-2.5 text-sm font-medium">
              <Checkbox checked={usePolicies} onCheckedChange={(v) => changed(setUsePolicies)(v === true)} />
              Ground the plan in indexed knowledge documents
            </label>
            {usePolicies ? (
              documents.length === 0 ? (
                <p className="text-muted-foreground pl-6.5 text-[13px]">No indexed documents in this workspace.</p>
              ) : (
                <div className="space-y-2 pl-6.5">
                  <p className="text-muted-foreground text-[13px]">
                    Optional: limit retrieval to specific documents (default: all indexed).
                  </p>
                  <div className="bg-muted/30 max-h-48 space-y-1 overflow-y-auto rounded-lg border p-2">
                    {documents.map((doc) => (
                      <label
                        key={doc.id}
                        className="hover:bg-background flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm transition-colors"
                      >
                        <Checkbox
                          checked={selectedDocs.includes(doc.id)}
                          onCheckedChange={(v) => toggleDoc(doc.id, v === true)}
                        />
                        <span className="truncate">{doc.name}</span>
                      </label>
                    ))}
                  </div>
                </div>
              )
            ) : null}
            <div className="space-y-2 pt-1">
              <p className="text-sm font-medium">Policy notes</p>
              <p className="text-muted-foreground text-[13px] leading-relaxed">
                Paste specific policy requirements without uploading documents. They are treated as
                untrusted reference text and cited as P1, P2, …
              </p>
              <PolicyNotesEditor notes={notes} onChange={changed(setNotes)} />
            </div>
          </FormSection>

          <FormSection
            step={3}
            id="step-requirement"
            title="Requirement"
            hint="What should the pipeline do? Name the columns, rules and output you expect."
          >
            <div className="space-y-2">
              <div className="flex items-baseline justify-between">
                <Label htmlFor="plan-requirement">Requirement</Label>
                <span
                  className={cn(
                    "text-xs tabular-nums transition-colors",
                    requirement.length > MAX_REQUIREMENT * 0.9 ? "text-warning-ink" : "text-muted-foreground",
                  )}
                >
                  {requirement.length}/{MAX_REQUIREMENT}
                </span>
              </div>
              <Textarea
                id="plan-requirement"
                rows={5}
                maxLength={MAX_REQUIREMENT}
                value={requirement}
                onChange={(e) => changed(setRequirement)(e.target.value)}
                placeholder="e.g. Clean the orders dataset per our data quality standard: remove duplicate orders, reject negative amounts and keep only valid countries."
                className="min-h-32 md:text-[15px]"
                required
              />
            </div>

            <div className={cn("grid gap-4", objective === "ml_features" ? "sm:grid-cols-2" : "max-w-xl")}>
              <div className="space-y-2">
                <Label htmlFor="plan-objective">Business objective</Label>
                <select
                  id="plan-objective"
                  value={objective}
                  onChange={(e) => setObjective(e.target.value as Objective | "")}
                  className="field-select"
                >
                  <option value="">Infer from the requirement</option>
                  {OBJECTIVES.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
                <p className="text-muted-foreground text-[13px] leading-relaxed">
                  Shapes the data recommendations (e.g. identifiers are keys for reporting but leakage risks for ML).
                </p>
              </div>
              {objective === "ml_features" ? (
                <div className="space-y-2">
                  <Label htmlFor="plan-target">Prediction target (optional)</Label>
                  {preview?.columns.length ? (
                    <select
                      id="plan-target"
                      value={target}
                      onChange={(e) => setTarget(e.target.value)}
                      className="field-select"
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
                  <p className="text-muted-foreground text-[13px]">Used to flag columns that may leak the target.</p>
                </div>
              ) : null}
            </div>
          </FormSection>

          <FormSection
            step={4}
            id="step-quality"
            title="Data quality and failure policy"
            hint="Decide what happens to records that fail validation, and when a run should stop."
          >
            <FailurePolicyFields
              bare
              value={policy}
              onChange={setPolicy}
              rows={mode === "dataset" ? (datasets?.find((d) => d.id === datasetId)?.row_count ?? null) : null}
            />
          </FormSection>

          <div className="space-y-3 px-5 pb-2 md:px-6">
            <ProviderDisclosure provider={provider} />
            {submitting ? <PlanningProgress seconds={seconds} /> : null}
            {error ? <ValidationErrors error={error} fallback="Planning failed." /> : null}
          </div>

          {/* Sticky action bar: the primary action stays reachable while the form scrolls. */}
          <div className="bg-card/90 sticky bottom-0 z-10 flex items-center justify-between gap-3 rounded-b-xl border-t px-5 py-4 backdrop-blur-md md:px-6">
            <div className="flex min-w-0 items-center gap-2">
              <Badge variant="outline" className="text-xs">
                Uses AI quota
              </Badge>
              <span className="text-muted-foreground hidden truncate text-[13px] md:inline">
                {!choice
                  ? "Choose a source to continue."
                  : !requirement.trim()
                    ? "Describe the requirement to continue."
                    : !toQualityPolicy(policy)
                      ? "Correct the rejection threshold to continue."
                      : "Ready to generate. The plan is validated before it is saved."}
              </span>
            </div>
            <Button
              type="submit"
              size="lg"
              disabled={submitting || !choice || !requirement.trim() || !toQualityPolicy(policy)}
            >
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
    <ProgressRail steps={progress} />
    </div>
  );
}

type RailStep = { id: string; label: string; state: "done" | "todo" | "optional" | "error"; detail: string };

/** Guided progress for the plan form: reflects the real form state; links scroll to each step. */
function ProgressRail({ steps }: { steps: RailStep[] }) {
  const [active, setActive] = useState(steps[0]?.id);
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible[0]) setActive(visible[0].target.id);
      },
      { rootMargin: "-80px 0px -55% 0px" },
    );
    for (const s of steps) {
      const el = document.getElementById(s.id);
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- ids are static
  }, []);
  const done = steps.filter((s) => s.state === "done").length;
  return (
    <nav aria-label="Plan progress" className="panel sticky top-[4.5rem] hidden p-4 2xl:block">
      <p className="eyebrow">Progress</p>
      <p className="mt-1 text-sm font-semibold">{done} of {steps.length} steps set</p>
      <div className="bg-muted mt-2 h-1 overflow-hidden rounded-full">
        <div className="brand-gradient h-full rounded-full transition-[width] duration-500" style={{ width: `${(done / steps.length) * 100}%` }} />
      </div>
      <ol className="mt-4 space-y-1">
        {steps.map((s, i) => (
          <li key={s.id}>
            <a
              href={`#${s.id}`}
              onClick={(e) => {
                e.preventDefault();
                document.getElementById(s.id)?.scrollIntoView({ behavior: "smooth", block: "start" });
              }}
              aria-current={active === s.id ? "step" : undefined}
              className={cn(
                "flex items-start gap-2.5 rounded-lg px-2 py-1.5 transition-colors",
                active === s.id ? "bg-primary/[0.07]" : "hover:bg-muted/60",
              )}
            >
              <span
                className={cn(
                  "mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full text-[10px] font-semibold ring-1",
                  s.state === "done" ? "bg-success text-white ring-success" : s.state === "error" ? "bg-destructive/10 text-destructive ring-destructive/30" : "bg-muted text-muted-foreground ring-border",
                )}
              >
                {s.state === "done" ? <Check className="size-3" aria-hidden /> : i + 1}
              </span>
              <span className="min-w-0">
                <span className="block text-[13px] font-medium">{s.label}</span>
                <span className={cn("block truncate text-xs", s.state === "error" ? "text-destructive" : "text-muted-foreground")}>{s.detail}</span>
              </span>
            </a>
          </li>
        ))}
      </ol>
      <p className="text-muted-foreground mt-4 border-t pt-3 text-xs leading-relaxed">
        The model sees only the schema, your requirement and policy text. It never sees record values.
      </p>
    </nav>
  );
}
