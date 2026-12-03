"use client";

import Link from "next/link";
import { ArrowDown, ArrowUp, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError } from "@/lib/api/client";
import { getExecution, type Execution, type ExecutionStatus } from "@/lib/api/executions";
import {
  getHistory,
  getRetryEligibility,
  retryExecution,
  type HistoryFilters,
  type HistoryItem,
  type RetryEligibility,
  type Trigger,
} from "@/lib/api/operations";
import { cn } from "@/lib/utils";

import { bytes, count, DASH, failureLabel, ms, pct, relative, shortId, when } from "./format";
import { Empty, ErrorNote, NativeSelect, OpsLink, RunStatus, Updated } from "./shared";
import { usePolling } from "./use-polling";

const PAGE = 25;
const STATUS_FILTERS: { label: string; value: ExecutionStatus[] }[] = [
  { label: "All", value: [] },
  { label: "Failed", value: ["failed", "timed_out"] },
  { label: "Succeeded", value: ["succeeded", "succeeded_with_warnings"] },
  { label: "Active", value: ["queued", "preparing", "running", "cancelling"] },
  { label: "Cancelled", value: ["cancelled"] },
];
const TRIGGERS: Record<Trigger, string> = { manual: "Manual", scheduled: "Scheduled", retry: "Retry" };
type SortKey = NonNullable<HistoryFilters["sort"]>;

export function ExecutionsTab({
  range,
  initial,
}: {
  range: { start: string; end: string };
  initial: { pipeline_id?: string; dataset_id?: string; schedule_id?: string; status?: string; execution?: string };
}) {
  const [statusIdx, setStatusIdx] = useState(() =>
    Math.max(0, STATUS_FILTERS.findIndex((f) => f.value.includes(initial.status as ExecutionStatus))),
  );
  const [trigger, setTrigger] = useState<"" | Trigger>("");
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<SortKey>("created_at");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<string | null>(initial.execution ?? null);
  const scope = { pipeline_id: initial.pipeline_id, dataset_id: initial.dataset_id, schedule_id: initial.schedule_id };

  useEffect(() => {
    const t = window.setTimeout(() => setQ(search.trim()), 300);
    return () => window.clearTimeout(t);
  }, [search]);

  const filters: HistoryFilters = {
    ...range,
    ...scope,
    status: STATUS_FILTERS[statusIdx].value,
    trigger: trigger || undefined,
    q: q || undefined,
    sort,
    order,
    offset,
    limit: PAGE,
  };
  const history = usePolling(
    (s) => getHistory(filters, s),
    [range.start.slice(0, 16), statusIdx, trigger, q, sort, order, offset, scope.pipeline_id, scope.dataset_id, scope.schedule_id],
  );

  const toggleSort = (key: SortKey) => {
    setOffset(0);
    if (sort === key) setOrder(order === "desc" ? "asc" : "desc");
    else {
      setSort(key);
      setOrder("desc");
    }
  };

  const sortHead = (k: SortKey, label: string, right = false) => (
    <TableHead className={cn(right && "text-right")} aria-sort={sort === k ? (order === "asc" ? "ascending" : "descending") : "none"}>
      <button type="button" className="inline-flex items-center gap-1" onClick={() => toggleSort(k)}>
        {label}
        {sort === k ? order === "desc" ? <ArrowDown className="size-3" aria-hidden /> : <ArrowUp className="size-3" aria-hidden /> : null}
      </button>
    </TableHead>
  );

  const page = history.data;
  const scoped = scope.pipeline_id || scope.dataset_id || scope.schedule_id;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">Status</span>
          <div className="flex gap-1" role="group" aria-label="Status filter">
            {STATUS_FILTERS.map((f, i) => (
              <Button
                key={f.label}
                size="sm"
                variant={i === statusIdx ? "default" : "outline"}
                className="h-8"
                aria-pressed={i === statusIdx}
                onClick={() => {
                  setStatusIdx(i);
                  setOffset(0);
                }}
              >
                {f.label}
              </Button>
            ))}
          </div>
        </div>
        <NativeSelect
          label="Trigger"
          value={trigger}
          onChange={(v) => {
            setTrigger(v as "" | Trigger);
            setOffset(0);
          }}
          options={[{ value: "", label: "Any trigger" }, ...Object.entries(TRIGGERS).map(([value, label]) => ({ value, label }))]}
        />
        <label className="flex min-w-56 flex-1 flex-col gap-1 text-xs">
          <span className="text-muted-foreground">Search</span>
          <Input
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setOffset(0);
            }}
            placeholder="Run ID, pipeline, dataset or schedule"
            maxLength={120}
            className="h-8"
          />
        </label>
        <Updated at={history.updatedAt} onRefresh={history.refresh} />
      </div>
      {scoped ? (
        <p className="text-muted-foreground text-xs">
          Showing runs for one {scope.pipeline_id ? "pipeline" : scope.dataset_id ? "dataset" : "schedule"}.{" "}
          <OpsLink tab="executions">Show all runs</OpsLink>
        </p>
      ) : null}
      <ErrorNote message={history.error} />

      {page && page.total === 0 ? (
        <Empty>No runs match these filters in this period.</Empty>
      ) : (
        <div className="rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                {sortHead("status", "Status")}
                <TableHead>Pipeline</TableHead>
                <TableHead>Input</TableHead>
                <TableHead>Trigger</TableHead>
                {sortHead("created_at", "Started")}
                {sortHead("duration_ms", "Duration", true)}
                {sortHead("input_rows", "Rows in", true)}
                {sortHead("rejected_rows", "Rejected", true)}
              </TableRow>
            </TableHeader>
            <TableBody>
              {(page?.items ?? []).map((r) => (
                <TableRow
                  key={r.id}
                  className="cursor-pointer"
                  onClick={() => setSelected(r.id)}
                  onKeyDown={(e) => (e.key === "Enter" ? setSelected(r.id) : null)}
                  tabIndex={0}
                  aria-label={`Run ${shortId(r.id)} details`}
                >
                  <TableCell>
                    <RunStatus status={r.status} />
                    {r.failure_code ? <p className="text-muted-foreground mt-0.5 text-[11px]">{failureLabel(r.failure_code)}</p> : null}
                  </TableCell>
                  <TableCell className="max-w-[200px]">
                    <p className="truncate font-mono text-xs">{r.pipeline_name ?? shortId(r.pipeline_id)}</p>
                    <p className="text-muted-foreground text-[11px]">v{r.version}</p>
                  </TableCell>
                  <TableCell className="max-w-[160px] truncate text-xs">
                    {r.dataset_name ?? DASH}
                    {r.dataset_deleted ? <span className="text-muted-foreground"> (deleted)</span> : null}
                  </TableCell>
                  <TableCell className="text-xs">
                    {TRIGGERS[r.trigger]}
                    {r.schedule_name ? <p className="text-muted-foreground max-w-[140px] truncate text-[11px]">{r.schedule_name}</p> : null}
                  </TableCell>
                  <TableCell className="text-xs" title={when(r.created_at)}>
                    {relative(r.created_at)}
                  </TableCell>
                  <TableCell className="text-right text-xs tabular-nums">{ms(r.duration_ms)}</TableCell>
                  <TableCell className="text-right text-xs tabular-nums">{count(r.input_rows)}</TableCell>
                  <TableCell className="text-right text-xs tabular-nums">{count(r.rejected_rows)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {page && page.total > PAGE ? (
        <div className="flex items-center justify-between text-xs">
          <span className="text-muted-foreground">
            {offset + 1}–{Math.min(offset + PAGE, page.total)} of {page.total}
          </span>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
              Previous
            </Button>
            <Button size="sm" variant="outline" disabled={offset + PAGE >= page.total} onClick={() => setOffset(offset + PAGE)}>
              Next
            </Button>
          </div>
        </div>
      ) : null}

      <ExecutionDetail key={selected ?? "none"} id={selected} onClose={() => setSelected(null)} onRetried={(id) => { setSelected(id); history.refresh(); }} row={page?.items.find((i) => i.id === selected)} />
    </div>
  );
}

const STAGES: [string, string][] = [
  ["queue_ms", "Waiting in queue"],
  ["prepare_ms", "Re-verification and staging"],
  ["sandbox_ms", "Sandbox (start to exit)"],
  ["pipeline_ms", "Pipeline code"],
  ["publish_ms", "Publishing results"],
];

export function ExecutionDetail({
  id,
  onClose,
  onRetried,
  row,
}: {
  id: string | null;
  onClose: () => void;
  onRetried: (id: string) => void;
  row?: HistoryItem;
}) {
  const [run, setRun] = useState<Execution | null>(null);
  const [verdict, setVerdict] = useState<RetryEligibility | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    Promise.all([getExecution(id, controller.signal), getRetryEligibility(id, controller.signal)])
      .then(([e, v]) => {
        setRun(e);
        setVerdict(v);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Could not load this run.");
      });
    return () => controller.abort();
  }, [id]);

  const timings = run?.metrics.timings ?? {};
  const totalStages = STAGES.reduce((s, [k]) => s + (timings[k as keyof typeof timings] ?? 0), 0);

  const retry = async () => {
    if (!run) return;
    setBusy(true);
    setError(null);
    try {
      const created = await retryExecution(run.id, `retry-${run.id}-${crypto.randomUUID()}`);
      onRetried(created.id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The retry could not be started.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Sheet open={id !== null} onOpenChange={(open) => (!open ? onClose() : null)}>
      <SheetContent side="right" className="w-full gap-0 overflow-y-auto sm:max-w-lg">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            Run {shortId(id)} {run ? <RunStatus status={run.status} /> : null}
          </SheetTitle>
          <SheetDescription>
            {row?.pipeline_name ?? "Pipeline"} v{run?.version ?? row?.version} · {run ? when(run.created_at) : "Loading…"}
          </SheetDescription>
        </SheetHeader>
        <div className="space-y-5 p-4 text-sm">
          <ErrorNote message={error} />
          {run ? (
            <>
              {run.failure_code ? (
                <section className="border-destructive/40 rounded-md border p-3">
                  <p className="font-medium">{failureLabel(run.failure_code)}</p>
                  <p className="text-muted-foreground mt-1 text-xs">{run.failure_reason}</p>
                </section>
              ) : null}

              <section>
                <h3 className="mb-2 text-xs font-medium uppercase tracking-wide">Rows (measured by the run)</h3>
                <dl className="grid grid-cols-3 gap-2 text-xs">
                  {(
                    [
                      ["Input", run.metrics.input_rows],
                      ["Output", run.metrics.output_rows],
                      ["Rejected", run.metrics.rejected_rows],
                      ["Filtered", run.metrics.filtered_rows],
                      ["Deduplicated", run.metrics.deduplicated_rows],
                    ] as const
                  ).map(([label, v]) => (
                    <div key={label} className="rounded-md border px-2 py-1.5">
                      <dt className="text-muted-foreground">{label}</dt>
                      <dd className="tabular-nums">{count(v)}</dd>
                    </div>
                  ))}
                  <div className="rounded-md border px-2 py-1.5">
                    <dt className="text-muted-foreground">Rejection rate</dt>
                    <dd className="tabular-nums">
                      {run.metrics.input_rows ? pct((run.metrics.rejected_rows ?? 0) / run.metrics.input_rows, 2) : DASH}
                    </dd>
                  </div>
                </dl>
              </section>

              <section>
                <h3 className="mb-2 text-xs font-medium uppercase tracking-wide">Where the time went</h3>
                {totalStages === 0 ? (
                  <p className="text-muted-foreground text-xs">No stage timings were recorded for this run.</p>
                ) : (
                  <ul className="space-y-1.5 text-xs">
                    {STAGES.map(([k, label]) => {
                      const v = timings[k as keyof typeof timings];
                      return (
                        <li key={k} className="grid grid-cols-[10rem_1fr_4rem] items-center gap-2">
                          <span className="text-muted-foreground">{label}</span>
                          <span className="bg-muted h-1.5 rounded-full">
                            {v !== undefined ? (
                              <span
                                className="block h-1.5 rounded-full"
                                style={{ width: `${Math.max(2, (v / Math.max(totalStages, 1)) * 100)}%`, background: "var(--viz-series-1)" }}
                              />
                            ) : null}
                          </span>
                          <span className="text-right tabular-nums">{ms(v)}</span>
                        </li>
                      );
                    })}
                  </ul>
                )}
                <p className="text-muted-foreground mt-2 text-[11px]">
                  Pipeline code runs inside the sandbox time. In {bytes(run.metrics.input_bytes)} · out {bytes(run.metrics.output_bytes)}.
                  Memory and CPU use are not measured by the runner.
                </p>
              </section>

              <section className="space-y-2">
                <h3 className="text-xs font-medium uppercase tracking-wide">Retry</h3>
                {verdict ? (
                  <>
                    <p className="text-xs">
                      <Badge variant="outline" className="mr-1.5 text-[10px] font-normal">
                        {verdict.category === "transient" ? "Transient failure" : verdict.category === "deterministic" ? "Deterministic failure" : "Not applicable"}
                      </Badge>
                      {verdict.explanation || null}
                    </p>
                    {verdict.reasons.length ? (
                      <ul className="text-muted-foreground list-disc space-y-0.5 pl-4 text-xs">
                        {verdict.reasons.map((r) => (
                          <li key={r}>{r}</li>
                        ))}
                      </ul>
                    ) : null}
                    <p className="text-muted-foreground text-[11px]">
                      Automatic infrastructure attempts: {verdict.infrastructure_attempts} of {verdict.max_infrastructure_attempts}. A retry
                      is a new run of the same approval; every approval check runs again.
                    </p>
                    <Button size="sm" disabled={!verdict.eligible || busy} onClick={retry}>
                      <RotateCcw className="size-3.5" aria-hidden />
                      {busy ? "Starting…" : "Retry run"}
                    </Button>
                    {verdict.attempts.length > 1 ? (
                      <ol className="mt-2 space-y-1 text-xs">
                        {verdict.attempts.map((a, i) => (
                          <li key={a.id} className="flex items-center gap-2">
                            <span className="text-muted-foreground w-14">{i === 0 ? "Original" : `Retry ${i}`}</span>
                            <RunStatus status={a.status} />
                            <span className={cn("font-mono", a.id === run.id && "font-semibold")}>{shortId(a.id)}</span>
                          </li>
                        ))}
                      </ol>
                    ) : null}
                  </>
                ) : (
                  <p className="text-muted-foreground text-xs">Checking…</p>
                )}
              </section>

              <section className="flex flex-wrap gap-3 border-t pt-3 text-xs">
                <Link className="underline-offset-4 hover:underline" href={`/pipelines?pipeline=${run.pipeline_id}&version=${run.version}`}>
                  Open in Pipeline Builder
                </Link>
                <OpsLink tab="lineage" params={{ kind: "execution", id: run.id }}>
                  View lineage
                </OpsLink>
                {run.schedule_id ? (
                  <OpsLink tab="schedules" params={{ schedule: run.schedule_id }}>
                    View schedule
                  </OpsLink>
                ) : null}
                {run.saved_dataset_id ? (
                  <Link className="underline-offset-4 hover:underline" href={`/datasets?dataset=${run.saved_dataset_id}`}>
                    Saved dataset
                  </Link>
                ) : null}
              </section>
            </>
          ) : null}
        </div>
      </SheetContent>
    </Sheet>
  );
}
