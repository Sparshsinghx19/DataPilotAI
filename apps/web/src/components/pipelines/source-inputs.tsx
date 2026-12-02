"use client";

import { useId } from "react";
import { EyeOff, Plus, ShieldCheck, Trash2 } from "lucide-react";

import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api/client";
import {
  DATA_TYPES,
  type ContextPreview,
  type DataType,
  type PlanningProvider,
  type PolicyNote,
  type ProviderEndpoint,
  type SchemaColumnInput,
  type SchemaSourceInput,
} from "@/lib/api/pipelines";

export function endpointLabel(endpoint: ProviderEndpoint | undefined): string {
  switch (endpoint?.scope) {
    case "local":
      return "a local endpoint on the API host";
    case "private":
      return "a private-network endpoint";
    case "external":
      return `an external endpoint (${endpoint.host})`;
    default:
      return "no configured endpoint";
  }
}

/** Shown before any inference: which model receives the planning context. */
export function ProviderDisclosure({ provider }: { provider: PlanningProvider | null }) {
  if (!provider) return null;
  if (!provider.configured) {
    return (
      <p className="text-muted-foreground text-xs">No language model is configured; planning is unavailable.</p>
    );
  }
  return (
    <p className="text-muted-foreground flex items-start gap-1.5 text-xs" data-testid="provider-disclosure">
      <ShieldCheck className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      <span>
        Generating sends the schema metadata, your requirement, policy notes and retrieved policy
        excerpts to <strong className="text-foreground">{provider.model}</strong> via {provider.provider} at{" "}
        {endpointLabel(provider.endpoint)}, up to {provider.max_inference_attempts} call(s) per plan. Records and
        sample values are not sent; column names and policy text may still be confidential.
      </span>
    </p>
  );
}

export const MAX_METADATA_BYTES = 1024 * 1024;
export const MAX_POLICY_NOTES = 5;
const NOTE_MAX = 2000;

const SELECT_CLASS =
  "border-input bg-background focus-visible:ring-ring/50 h-8 rounded-md border px-2 text-xs outline-none focus-visible:ring-3";

/**
 * Read a `datapilot.schema.v1` metadata file. Only structure is checked here; the server is the
 * authority (strict validation via the context-preview endpoint before anything is planned).
 */
export async function readMetadataFile(file: File): Promise<SchemaSourceInput> {
  if (file.size > MAX_METADATA_BYTES) throw new Error("Metadata files must be at most 1 MB.");
  let parsed: unknown;
  try {
    parsed = JSON.parse(await file.text());
  } catch {
    throw new Error("The file is not valid JSON.");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("The file must contain one JSON object (datapilot.schema.v1).");
  }
  return { ...(parsed as SchemaSourceInput), origin: "metadata_file" };
}

export function emptyColumn(): SchemaColumnInput {
  return { name: "", type: "string", nullable: true };
}

/** Field-level validation messages from a 422 response (input values are never echoed). */
export function ValidationErrors({ error, fallback }: { error: unknown; fallback: string }) {
  const details = error instanceof ApiError ? error.details : [];
  return (
    <ErrorNotice error={error} fallback={error instanceof Error ? error.message : fallback}>
      {details.length ? (
        <ul className="mt-1 list-disc space-y-0.5 pl-4">
          {details.slice(0, 8).map((d, i) => (
            <li key={i}>
              {d.field ? <code>{d.field.replace(/^body\./, "")}: </code> : null}
              {d.message}
            </li>
          ))}
        </ul>
      ) : null}
    </ErrorNotice>
  );
}

export function SchemaEditor({
  columns,
  onChange,
}: {
  columns: SchemaColumnInput[];
  onChange: (columns: SchemaColumnInput[]) => void;
}) {
  const id = useId();
  const update = (index: number, patch: Partial<SchemaColumnInput>) =>
    onChange(columns.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  return (
    <div className="space-y-2">
      <div className="relative overflow-x-auto rounded-md border">
        <table className="w-full min-w-[28rem] text-xs">
          <thead className="bg-muted/50 text-muted-foreground text-left">
            <tr>
              <th className="px-2 py-1.5 font-medium">Column name</th>
              <th className="px-2 py-1.5 font-medium">Type</th>
              <th className="px-2 py-1.5 font-medium">Nullable</th>
              <th className="px-2 py-1.5">
                <span className="sr-only">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {columns.map((column, index) => (
              <tr key={index} className="border-t">
                <td className="px-2 py-1">
                  <Input
                    aria-label={`Column ${index + 1} name`}
                    value={column.name}
                    maxLength={128}
                    onChange={(e) => update(index, { name: e.target.value })}
                    className="h-8 font-mono text-xs"
                    placeholder="order_id"
                  />
                </td>
                <td className="px-2 py-1">
                  <select
                    aria-label={`Column ${index + 1} type`}
                    value={column.type}
                    onChange={(e) => update(index, { type: e.target.value as DataType })}
                    className={SELECT_CLASS}
                  >
                    {DATA_TYPES.map((t) => (
                      <option key={t} value={t}>
                        {t}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="px-2 py-1">
                  <Checkbox
                    id={`${id}-nullable-${index}`}
                    aria-label={`Column ${index + 1} nullable`}
                    checked={column.nullable}
                    onCheckedChange={(v) => update(index, { nullable: v === true })}
                  />
                </td>
                <td className="px-2 py-1 text-right">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove column ${index + 1}`}
                    disabled={columns.length === 1}
                    onClick={() => onChange(columns.filter((_, i) => i !== index))}
                  >
                    <Trash2 className="size-3.5" aria-hidden />
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={columns.length >= 500}
        onClick={() => onChange([...columns, emptyColumn()])}
      >
        <Plus className="size-3.5" aria-hidden /> Add column
      </Button>
    </div>
  );
}

export function PolicyNotesEditor({
  notes,
  onChange,
}: {
  notes: PolicyNote[];
  onChange: (notes: PolicyNote[]) => void;
}) {
  const update = (index: number, patch: Partial<PolicyNote>) =>
    onChange(notes.map((n, i) => (i === index ? { ...n, ...patch } : n)));
  return (
    <div className="space-y-2">
      {notes.map((note, index) => (
        <div key={index} className="space-y-1.5 rounded-md border p-2.5">
          <div className="flex items-center gap-2">
            <span className="text-muted-foreground w-7 text-xs font-medium">P{index + 1}</span>
            <Input
              aria-label={`Policy note ${index + 1} title`}
              value={note.title}
              maxLength={120}
              onChange={(e) => update(index, { title: e.target.value })}
              placeholder="e.g. Finance data standard §4"
              className="h-8 text-xs"
            />
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={`Remove policy note ${index + 1}`}
              onClick={() => onChange(notes.filter((_, i) => i !== index))}
            >
              <Trash2 className="size-3.5" aria-hidden />
            </Button>
          </div>
          <Textarea
            aria-label={`Policy note ${index + 1} text`}
            rows={3}
            maxLength={NOTE_MAX}
            value={note.text}
            onChange={(e) => update(index, { text: e.target.value })}
            placeholder="Paste the policy requirement only (no customer data or credentials)."
            className="text-xs"
          />
        </div>
      ))}
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={notes.length >= MAX_POLICY_NOTES}
        onClick={() => onChange([...notes, { title: "", text: "" }])}
      >
        <Plus className="size-3.5" aria-hidden /> Add policy note
      </Button>
    </div>
  );
}

const FIELD_LABELS: Record<string, string> = {
  name: "column name",
  type: "type",
  nullable: "nullability",
  null_pct: "null %",
  distinct: "distinct count",
  min: "min",
  max: "max",
  mean: "mean",
  description: "column description",
};

/** What the configured provider receives for this plan, and what it never receives. */
export function ContextDisclosure({ preview }: { preview: ContextPreview }) {
  const d = preview.disclosure;
  const documents =
    d.policy_documents === "none"
      ? "no indexed documents"
      : `up to ${d.policy_max_chars.toLocaleString()} characters of excerpts from ${
          d.policy_documents === "all" ? "all indexed documents" : "the selected documents"
        }`;
  return (
    <section aria-label="Model context disclosure" className="space-y-2 rounded-lg border p-3 text-xs">
      <p className="flex items-center gap-1.5 text-sm font-medium">
        <ShieldCheck className="text-primary size-4" aria-hidden />
        Sent to {d.model ? <code>{d.model}</code> : "the model"}
        {d.provider ? <span className="text-muted-foreground font-normal">({d.provider})</span> : null}
        <span className="text-muted-foreground font-normal">at {endpointLabel(d.endpoint)}</span>
      </p>
      <ul className="text-muted-foreground list-disc space-y-0.5 pl-4">
        <li>
          {d.columns_sent} column(s): {d.column_fields.map((f) => FIELD_LABELS[f] ?? f).join(", ")}
          {d.columns_omitted ? ` (${d.columns_omitted} more omitted)` : ""}
        </li>
        <li>{d.row_count_sent ? "Row count" : "No row count"}</li>
        <li>
          Policies: {d.policy_notes} policy note(s) and {documents}
        </li>
        <li>{d.also_sent.join(", ")}</li>
      </ul>
      <p className="flex items-center gap-1.5">
        <EyeOff className="size-3.5" aria-hidden />
        Never sent: {d.never_sent.join(", ")}.
      </p>
      {d.caveat ? <p className="text-muted-foreground">{d.caveat}</p> : null}
      {preview.messages ? (
        <details>
          <summary className="cursor-pointer font-medium">
            Exact first request ({preview.messages.length} messages
            {preview.policy_sources.length ? `, sources ${preview.policy_sources.map((s) => s.source_id).join(", ")}` : ""})
          </summary>
          {preview.messages.map((m, i) => (
            <div key={i} className="mt-1.5">
              <p className="text-muted-foreground font-mono text-[11px]">{m.role}</p>
              <pre className="bg-muted/40 max-h-56 overflow-auto rounded-md p-2 font-mono text-[11px] whitespace-pre-wrap">
                {m.content}
              </pre>
            </div>
          ))}
          <p className="text-muted-foreground mt-1 font-mono text-[10px] break-all">sha256 {preview.prompt_sha256}</p>
        </details>
      ) : (
        <details>
          <summary className="cursor-pointer font-medium">Exact dataset context</summary>
          <pre className="bg-muted/40 mt-1.5 max-h-56 overflow-auto rounded-md p-2 font-mono text-[11px] whitespace-pre-wrap">
            {preview.dataset_context}
          </pre>
          <p className="text-muted-foreground mt-1">Enter a requirement to preview the complete first request.</p>
        </details>
      )}
    </section>
  );
}
