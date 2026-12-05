"use client";

import { Trash2 } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api/client";
import { listDatasets } from "@/lib/api/datasets";
import {
  compareSchemas,
  createRule,
  deleteRule,
  getQuality,
  getSchemaChanges,
  listRules,
  updateRule,
  type RuleKind,
  type SchemaComparison,
  type SchemaDiff,
  type Severity,
} from "@/lib/api/operations";
import { listPipelines, type PipelineSummary } from "@/lib/api/pipelines";
import type { Dataset } from "@/lib/api/types";

import { LineChart } from "./charts";
import { count, pct, pipelineLabel, relative, shortId, when } from "./format";
import { Empty, ErrorNote, NativeSelect, OpsLink, SeverityBadge, Updated } from "./shared";
import { usePolling } from "./use-polling";

const RULES: Record<RuleKind, { label: string; needs: "percent" | "column" | "none"; help: string }> = {
  rejection_rate: { label: "Rejection rate above", needs: "percent", help: "Share of input rows rejected by validations." },
  null_percentage: { label: "Empty values in a column above", needs: "column", help: "Share of output rows with no value in the column." },
  volume_change: { label: "Input volume changes by more than", needs: "percent", help: "Compared with the median of recent successful runs of the same version." },
  empty_output: { label: "Output is empty", needs: "none", help: "A successful run wrote no rows." },
  empty_input: { label: "Input is empty", needs: "none", help: "A run read no rows." },
};

export function QualityTab({ range, initial }: { range: { start: string; end: string }; initial: { pipeline_id?: string } }) {
  const [pipelines, setPipelines] = useState<PipelineSummary[]>([]);
  const [pipelineId, setPipelineId] = useState(initial.pipeline_id ?? "");

  useEffect(() => {
    const c = new AbortController();
    listPipelines(c.signal)
      .then((r) => setPipelines(r.items))
      .catch(() => setPipelines([]));
    return () => c.abort();
  }, []);

  const trend = usePolling((s) => getQuality({ ...range, pipeline_id: pipelineId || undefined }, s), [range.start.slice(0, 16), pipelineId], 30_000);
  const changes = usePolling((s) => getSchemaChanges(pipelineId || undefined, s), [pipelineId], 0);
  const rules = usePolling((s) => listRules(s), [], 0);
  const q = trend.data;
  const rejectionRule = (rules.data ?? []).find(
    (r) => r.kind === "rejection_rate" && r.enabled && (r.pipeline_id === null || r.pipeline_id === pipelineId),
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <NativeSelect
          label="Pipeline"
          value={pipelineId}
          onChange={setPipelineId}
          className="min-w-64"
          options={[{ value: "", label: "All pipelines" }, ...pipelines.map((p) => ({ value: p.id, label: pipelineLabel(p, pipelines) }))]}
        />
        <Updated at={trend.updatedAt} onRefresh={trend.refresh} />
      </div>
      <ErrorNote message={trend.error} />

      <Card>
        <CardContent className="space-y-3 pt-6">
          <LineChart
            title="Rejection rate per run"
            format={(v) => pct(v, 1)}
            threshold={rejectionRule?.threshold_percent != null ? { value: rejectionRule.threshold_percent / 100, label: `Rule: ${rejectionRule.threshold_percent}%` } : null}
            points={(q?.points ?? []).map((p) => ({
              key: p.execution_id,
              at: new Date(p.at),
              value: p.rejection_rate,
              label: new Date(p.at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }),
              detail: (
                <span className="text-muted-foreground block">
                  {p.pipeline_name} v{p.version} · {count(p.rejected_rows)} of {count(p.input_rows)} rows
                </span>
              ),
            }))}
          />
          {q?.mixed_series ? (
            <p className="text-muted-foreground text-xs">
              This view mixes {q.series_count} pipeline versions or inputs; rates are comparable only within one. Pick a pipeline to
              narrow it.
            </p>
          ) : null}
          <p className="text-muted-foreground text-[11px]">
            Rejected rows failed a validation; filtered and deduplicated rows were removed on purpose and are not counted as rejected.
            Runs without row measurements leave a gap instead of a zero.
          </p>
        </CardContent>
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Top rejection reasons</CardTitle>
            <CardDescription>Across the runs in this period, from each run&apos;s recorded rejections.</CardDescription>
          </CardHeader>
          <CardContent>
            {q && q.top_rejection_reasons.length === 0 ? (
              <Empty>No rejected rows in this period.</Empty>
            ) : (
              <ul className="space-y-2 text-sm">
                {(q?.top_rejection_reasons ?? []).map((r) => {
                  const max = q?.top_rejection_reasons[0]?.count ?? 1;
                  return (
                    <li key={`${r.step_id}:${r.reason}`} className="space-y-1">
                      <div className="flex justify-between gap-2 text-xs">
                        <span className="min-w-0 truncate">
                          <span className="font-mono">{r.step_id}</span> · {r.reason}
                        </span>
                        <span className="tabular-nums">{count(r.count)}</span>
                      </div>
                      <div className="bg-muted h-1.5 rounded-full">
                        <div className="h-1.5 rounded-full" style={{ width: `${(r.count / max) * 100}%`, background: "var(--viz-series-1)" }} />
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">Schema changes between runs</CardTitle>
            <CardDescription>
              Compared column by column. A missing and an added column are never assumed to be a rename.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ErrorNote message={changes.error} />
            {changes.data && changes.data.comparisons === 0 ? (
              <Empty>
                Insufficient comparable history: a comparison needs at least two runs of the same pipeline with a recorded input schema
                {changes.data.runs_observed === 1 ? " (one run so far)" : ""}.
              </Empty>
            ) : changes.data && changes.data.changes.length === 0 ? (
              <Empty>
                No input schema changed across {changes.data.comparisons} comparison{changes.data.comparisons === 1 ? "" : "s"} of consecutive runs.
              </Empty>
            ) : (
              <ul className="space-y-3 text-xs">
                {(changes.data?.changes ?? []).slice(0, 10).map((c) => (
                  <li key={c.execution_id} className="rounded-md border p-2.5">
                    <p className="flex justify-between gap-2">
                      <span className="font-medium">{c.pipeline_name}</span>
                      <OpsLink tab="executions" params={{ execution: c.execution_id }}>
                        {relative(c.at)}
                      </OpsLink>
                    </p>
                    <p className="text-muted-foreground">
                      {c.previous_dataset_name ?? "previous input"} → {c.dataset_name ?? "input"}
                    </p>
                    <DiffList diff={c} />
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>

      <SchemaCompare pipelines={pipelines} pipelineId={pipelineId} />
      <RulesCard pipelines={pipelines} rules={rules} />
      {q && q.events.length ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Quality events</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="space-y-1 text-xs">
              {q.events.slice(0, 20).map((e, i) => (
                <li key={`${e.execution_id}-${i}`} className="flex gap-2">
                  <span className="text-muted-foreground w-36 shrink-0">{when(e.at)}</span>
                  <span>{e.message}</span>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}

function DiffList({ diff }: { diff: SchemaDiff }) {
  if (diff.identical) return <p className="text-muted-foreground mt-1">Identical schemas.</p>;
  return (
    <ul className="mt-1 space-y-0.5">
      {diff.missing.map((c) => (
        <li key={`m-${c}`}>
          <span className="text-destructive">Missing</span> <span className="font-mono">{c}</span>
        </li>
      ))}
      {diff.added.map((c) => (
        <li key={`a-${c}`}>
          <span className="text-sky-700 dark:text-sky-400">Added</span> <span className="font-mono">{c}</span>
        </li>
      ))}
      {diff.changes.map((c) => (
        <li key={`c-${c.column}-${c.kind}`}>
          <span className="text-amber-700 dark:text-amber-400">Changed {c.kind}</span> <span className="font-mono">{c.column}</span>:{" "}
          {c.from} → {c.to}
        </li>
      ))}
      {diff.order_changed ? <li className="text-muted-foreground">Column order changed.</li> : null}
    </ul>
  );
}

function SchemaCompare({ pipelines, pipelineId }: { pipelines: PipelineSummary[]; pipelineId: string }) {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [left, setLeft] = useState("");
  const [right, setRight] = useState("");
  const [result, setResult] = useState<SchemaComparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pipeline = pipelines.find((p) => p.id === pipelineId);

  useEffect(() => {
    const c = new AbortController();
    listDatasets({ limit: 100 }, c.signal)
      .then((r) => setDatasets(r.items))
      .catch(() => setDatasets([]));
    return () => c.abort();
  }, []);

  const run = async () => {
    setError(null);
    setResult(null);
    try {
      setResult(
        await compareSchemas({
          dataset_id: left,
          against_dataset_id: right || undefined,
          pipeline_id: pipeline?.id,
          version: pipeline?.latest_version,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not compare these schemas.");
    }
  };

  const options = [{ value: "", label: "Select a dataset" }, ...datasets.map((d) => ({ value: d.id, label: d.name }))];
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Compare schemas</CardTitle>
        <CardDescription>
          Check a dataset against another dataset{pipeline ? ` and against what ${pipeline.name} v${pipeline.latest_version} expects` : ""}.
          Nothing is changed or repaired.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-end gap-3">
          <NativeSelect label="Dataset" value={left} onChange={setLeft} options={options} className="min-w-56" />
          <NativeSelect label="Compared with (optional)" value={right} onChange={setRight} options={options} className="min-w-56" />
          <Button size="sm" disabled={!left || (!right && !pipeline)} onClick={run}>
            Compare
          </Button>
        </div>
        <ErrorNote message={error} />
        {result ? (
          <div className="grid gap-3 text-xs md:grid-cols-2">
            {result.against_dataset ? (
              <div className="rounded-md border p-3">
                <p className="font-medium">Against {result.against_dataset.name}</p>
                <DiffList diff={result.against_dataset} />
              </div>
            ) : null}
            {result.against_plan ? (
              <div className="rounded-md border p-3">
                <p className="font-medium">
                  Against the plan: {result.against_plan.compatible ? "compatible" : "not compatible"}
                </p>
                <DiffList diff={result.against_plan} />
                {result.against_plan.findings.map((f) => (
                  <p key={f.code + f.message} className="text-muted-foreground mt-1">
                    {f.message}
                  </p>
                ))}
                <p className="text-muted-foreground mt-2">{result.against_plan.note}</p>
              </div>
            ) : null}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

function RulesCard({ pipelines, rules }: { pipelines: PipelineSummary[]; rules: ReturnType<typeof usePolling<Awaited<ReturnType<typeof listRules>>>> }) {
  const [kind, setKind] = useState<RuleKind>("rejection_rate");
  const [pipelineId, setPipelineId] = useState("");
  const [threshold, setThreshold] = useState("5");
  const [column, setColumn] = useState("");
  const [severity, setSeverity] = useState<Severity>("warning");
  const [error, setError] = useState<string | null>(null);
  const meta = RULES[kind];

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      rules.refresh();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The rule could not be saved.");
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Monitoring rules</CardTitle>
        <CardDescription>
          Rules raise alerts after a run finishes. They never change a run&apos;s result; only the pipeline&apos;s own failure policy
          can stop a run.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <ErrorNote message={rules.error ?? error} />
        {rules.data && rules.data.length === 0 ? (
          <p className="text-muted-foreground text-sm">No rules yet.</p>
        ) : (
          <ul className="divide-y rounded-md border text-sm">
            {(rules.data ?? []).map((r) => (
              <li key={r.id} className="flex flex-wrap items-center gap-3 px-3 py-2">
                <SeverityBadge severity={r.severity} />
                <span className="min-w-0 flex-1">
                  {RULES[r.kind].label}
                  {r.threshold_percent !== null ? ` ${r.threshold_percent}%` : ""}
                  {r.column ? (
                    <>
                      {" "}
                      (<span className="font-mono">{r.column}</span>)
                    </>
                  ) : null}
                  <span className="text-muted-foreground">
                    {" · "}
                    {r.pipeline_id ? (
                      <>
                        applies to pipeline {r.pipeline_name ?? "(deleted)"} <span className="font-mono">{shortId(r.pipeline_id)}</span>
                      </>
                    ) : (
                      "applies to all pipelines"
                    )}
                  </span>
                </span>
                <label className="flex items-center gap-1.5 text-xs">
                  <input type="checkbox" checked={r.enabled} onChange={(e) => act(() => updateRule(r.id, { enabled: e.target.checked }))} />
                  Enabled
                </label>
                <Button size="icon" variant="ghost" className="size-7" aria-label="Delete rule" onClick={() => act(() => deleteRule(r.id))}>
                  <Trash2 className="size-3.5" aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
        )}
        <form
          className="flex flex-wrap items-end gap-3"
          aria-label="New monitoring rule"
          onSubmit={(e) => {
            e.preventDefault();
            void act(async () => {
              await createRule({
                kind,
                pipeline_id: pipelineId || null,
                threshold_percent: meta.needs === "none" ? null : Number(threshold),
                column: meta.needs === "column" ? column.trim() : null,
                severity,
              });
              setColumn("");
            });
          }}
        >
          <NativeSelect
            label="Alert when"
            value={kind}
            onChange={(v) => setKind(v as RuleKind)}
            options={Object.entries(RULES).map(([value, m]) => ({ value, label: m.label }))}
          />
          {meta.needs !== "none" ? (
            <label className="flex w-24 flex-col gap-1 text-xs">
              <span className="text-muted-foreground">Percent</span>
              <Input type="number" min={0} max={kind === "volume_change" ? 100000 : 100} step="0.01" value={threshold} onChange={(e) => setThreshold(e.target.value)} className="h-8" required />
            </label>
          ) : null}
          {meta.needs === "column" ? (
            <label className="flex w-40 flex-col gap-1 text-xs">
              <span className="text-muted-foreground">Column</span>
              <Input value={column} onChange={(e) => setColumn(e.target.value)} className="h-8 font-mono" maxLength={255} required />
            </label>
          ) : null}
          <NativeSelect
            label="Pipeline"
            value={pipelineId}
            onChange={setPipelineId}
            options={[{ value: "", label: "All pipelines" }, ...pipelines.map((p) => ({ value: p.id, label: pipelineLabel(p, pipelines) }))]}
          />
          <NativeSelect
            label="Severity"
            value={severity}
            onChange={(v) => setSeverity(v as Severity)}
            options={[
              { value: "warning", label: "Warning" },
              { value: "critical", label: "Critical" },
              { value: "info", label: "Info" },
            ]}
          />
          <Button size="sm" type="submit">
            Add rule
          </Button>
        </form>
        <p className="text-muted-foreground text-[11px]">{meta.help}</p>
      </CardContent>
    </Card>
  );
}
