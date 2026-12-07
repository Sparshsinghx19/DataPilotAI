"use client";

import "@xyflow/react/dist/style.css";

import {
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
  type ReactFlowInstance,
} from "@xyflow/react";
import { CalendarClock, Database, FileOutput, FileWarning, GitBranch, Play } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { listDatasets } from "@/lib/api/datasets";
import { getExecution } from "@/lib/api/executions";
import { getColumnLineage, getLineage, type ColumnLineage, type LineageGraph, type LineageNode } from "@/lib/api/operations";
import { listPipelines, type PipelineSummary } from "@/lib/api/pipelines";
import type { Dataset } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import { bytes, count, ms, pipelineLabel, shortId, when } from "./format";
import { dependencies, layout, NODE_H, NODE_W, recenterTarget } from "./lineage-layout";
import { Empty, ErrorNote, NativeSelect, OpsLink, RunStatus } from "./shared";
import { usePolling } from "./use-polling";

const ICONS = {
  dataset: Database,
  version: GitBranch,
  execution: Play,
  output: FileOutput,
  rejected: FileWarning,
  schedule: CalendarClock,
} as const;
const TYPE_LABEL = { dataset: "Dataset", version: "Pipeline version", execution: "Run", output: "Output", rejected: "Rejected records", schedule: "Schedule" } as const;

type FlowData = { node: LineageNode; center: boolean; dim: boolean; related: boolean };

function LineageCard({ data, selected }: NodeProps<Node<FlowData>>) {
  const n = data.node;
  const Icon = ICONS[n.type];
  const muted = !n.materialized && n.type !== "version" && n.type !== "schedule";
  return (
    <div
      className={cn(
        "bg-card rounded-lg border px-2.5 py-2 text-left shadow-card transition-[opacity,box-shadow,border-color] duration-200",
        data.center && "ring-primary/60 ring-2",
        data.related && !selected && "border-primary/50",
        selected && "border-primary shadow-raised ring-primary/30 ring-3",
        data.dim && "opacity-30",
        n.status === "deleted" && "border-dashed",
        muted && "opacity-80",
      )}
      style={{ width: NODE_W, height: NODE_H }}
    >
      <Handle type="target" position={Position.Left} className="!size-1.5 !border-0 !bg-transparent" />
      <p className="text-muted-foreground flex items-center gap-1 text-[10px] uppercase tracking-wide">
        <Icon className="size-3" aria-hidden />
        {TYPE_LABEL[n.type]}
        {n.status === "deleted" ? " · deleted" : n.status === "expired" ? " · expired" : ""}
      </p>
      <p className="truncate text-xs font-medium" title={n.label}>
        {n.label}
      </p>
      <p className="text-muted-foreground truncate text-[10px]">
        {n.type === "execution" ? (n.status as string).replaceAll("_", " ") : n.type === "dataset" ? `${count(n.meta.rows as number | null)} rows` : n.created_at ? when(n.created_at) : ""}
      </p>
      <Handle type="source" position={Position.Right} className="!size-1.5 !border-0 !bg-transparent" />
    </div>
  );
}

const nodeTypes = { lineage: LineageCard };

export function LineageTab({ initial }: { initial: { kind?: string; id?: string } }) {
  const [root, setRoot] = useState<{ kind: string; id: string } | null>(initial.kind && initial.id ? { kind: initial.kind, id: initial.id } : null);
  const [direction, setDirection] = useState<"both" | "upstream" | "downstream">("both");
  const [depth, setDepth] = useState(4);
  const [selected, setSelected] = useState<LineageNode | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [pipelines, setPipelines] = useState<PipelineSummary[]>([]);

  useEffect(() => {
    const c = new AbortController();
    listDatasets({ limit: 100 }, c.signal).then((r) => setDatasets(r.items)).catch(() => setDatasets([]));
    listPipelines(c.signal).then((r) => setPipelines(r.items)).catch(() => setPipelines([]));
    return () => c.abort();
  }, []);

  const graph = usePolling<LineageGraph | null>(
    (s) => (root ? getLineage({ ...root, direction, depth }, s) : Promise.resolve(null)),
    [root?.kind, root?.id, direction, depth],
    0,
  );

  const g = graph.data;
  const [flow, setFlow] = useState<ReactFlowInstance<Node<FlowData>, Edge> | null>(null);
  const related = useMemo(() => (g && selected ? dependencies(selected.id, g.edges) : null), [g, selected]);

  // Focus: fit the view to the selected node and everything it depends on or feeds.
  useEffect(() => {
    if (!flow || !related) return;
    flow.fitView({ nodes: [...related].map((id) => ({ id })), padding: 0.25, duration: 400, maxZoom: 1.2 });
  }, [flow, related]);

  const { nodes, edges } = useMemo(() => {
    if (!g) return { nodes: [] as Node<FlowData>[], edges: [] as Edge[] };
    const pos = layout(g.nodes, g.edges);
    const center = new Set(g.center);
    return {
      nodes: g.nodes.map((n) => ({
        id: n.id,
        type: "lineage",
        position: pos.get(n.id) ?? { x: 0, y: 0 },
        data: { node: n, center: center.has(n.id), dim: related ? !related.has(n.id) : false, related: related?.has(n.id) ?? false },
        draggable: false,
        connectable: false,
      })),
      edges: g.edges.map((e) => {
        const on = related ? related.has(e.source) && related.has(e.target) : false;
        return {
          id: e.id,
          source: e.source,
          target: e.target,
          // No edge labels: they overlap in dense graphs. The legend explains dashed (planned) edges.
          animated: on,
          markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: on ? "var(--primary)" : undefined },
          style: {
            strokeWidth: on ? 2 : 1.5,
            strokeDasharray: e.planned ? "5 4" : undefined,
            stroke: on ? "var(--primary)" : "var(--viz-axis)",
            opacity: related && !on ? 0.2 : 1,
          },
        };
      }),
    };
  }, [g, related]);

  const pick = (value: string) => {
    if (!value) return setRoot(null);
    const [kind, id] = value.split(":", 2);
    setSelected(null);
    setRoot({ kind, id });
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <NativeSelect
          label="Start from"
          value={root ? `${root.kind}:${root.id}` : ""}
          onChange={pick}
          className="min-w-72"
          options={[
            { value: "", label: "Select a dataset or pipeline" },
            ...datasets.map((d) => ({ value: `dataset:${d.id}`, label: `Dataset · ${d.name}` })),
            ...pipelines.map((p) => ({ value: `pipeline:${p.id}`, label: `Pipeline · ${pipelineLabel(p, pipelines)}` })),
            ...(root && !["dataset", "pipeline"].includes(root.kind) ? [{ value: `${root.kind}:${root.id}`, label: `${root.kind} ${shortId(root.id)}` }] : []),
          ]}
        />
        <NativeSelect
          label="Direction"
          value={direction}
          onChange={(v) => setDirection(v as typeof direction)}
          options={[
            { value: "both", label: "Upstream and downstream" },
            { value: "upstream", label: "Upstream (where it came from)" },
            { value: "downstream", label: "Downstream (what it produced)" },
          ]}
        />
        <NativeSelect
          label="Depth"
          value={String(depth)}
          onChange={(v) => setDepth(Number(v))}
          options={[1, 2, 3, 4, 6, 8].map((d) => ({ value: String(d), label: `${d} step${d > 1 ? "s" : ""}` }))}
        />
      </div>
      <p className="text-muted-foreground text-xs">
        Lineage is built only from recorded provenance: approvals, runs and saved outputs. Dashed edges are planned dependencies
        (the dataset a plan was built from), not runs. Failed runs produce nothing downstream.
      </p>
      <ErrorNote message={graph.error} />
      {!root ? (
        <Empty>Choose a dataset or pipeline to trace its lineage.</Empty>
      ) : (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_20rem]">
          <div className="bg-canvas relative h-[540px] overflow-hidden rounded-xl border" aria-label="Lineage graph">
            {g && g.nodes.length ? (
              <ReactFlow
                nodes={nodes}
                edges={edges}
                nodeTypes={nodeTypes}
                fitView
                fitViewOptions={{ padding: 0.2, maxZoom: 1.2 }}
                minZoom={0.2}
                nodesDraggable={false}
                nodesConnectable={false}
                onInit={setFlow}
                onNodeClick={(_, n) => setSelected((n.data as FlowData).node)}
                onPaneClick={() => setSelected(null)}
                proOptions={{ hideAttribution: true }}
              >
                <Controls showInteractive={false} />
              </ReactFlow>
            ) : (
              <p className="text-muted-foreground p-6 text-sm">{graph.loading ? "Loading…" : "No lineage recorded."}</p>
            )}
            {g && g.nodes.length ? (
              <div className="glass text-muted-foreground absolute top-2.5 right-2.5 flex items-center gap-3 rounded-lg border px-2.5 py-1.5 text-[11px]">
                <span className="flex items-center gap-1.5">
                  <svg width="22" height="6" aria-hidden><line x1="0" y1="3" x2="22" y2="3" stroke="var(--viz-axis)" strokeWidth="1.5" /></svg>
                  Recorded
                </span>
                <span className="flex items-center gap-1.5">
                  <svg width="22" height="6" aria-hidden><line x1="0" y1="3" x2="22" y2="3" stroke="var(--viz-axis)" strokeWidth="1.5" strokeDasharray="5 4" /></svg>
                  Planned from
                </span>
                {selected ? (
                  <button type="button" className="text-foreground font-medium" onClick={() => setSelected(null)}>
                    Clear focus
                  </button>
                ) : (
                  <span>Select a node to highlight its dependencies</span>
                )}
              </div>
            ) : null}
          </div>
          <aside className="space-y-3">
            {g && (g.truncated.length > 0 || g.limited) ? (
              <p className="rounded-md border px-3 py-2 text-xs">
                Partial graph:{" "}
                {g.limited ? `capped at ${g.max_nodes} nodes. ` : ""}
                {g.truncated.length ? `${g.truncated.length} node(s) have more connections than shown. ` : ""}
                Select a node and re-centre on it to explore further.
              </p>
            ) : null}
            {selected ? (
              <NodeDetail node={selected} onRecenter={(t) => { setSelected(null); setRoot(t); }} />
            ) : (
              <p className="text-muted-foreground text-xs">Select a node for details.</p>
            )}
          </aside>
        </div>
      )}
      {selected && (selected.type === "version" || selected.type === "execution") ? <ColumnsCard key={selected.id} node={selected} /> : null}
    </div>
  );
}

function NodeDetail({ node: n, onRecenter }: { node: LineageNode; onRecenter: (t: { kind: string; id: string }) => void }) {
  const target = recenterTarget(n);
  const m = n.meta as Record<string, unknown>;
  const raw = n.id.split(":", 2)[1];
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardDescription>{TYPE_LABEL[n.type]}</CardDescription>
        <CardTitle className="text-sm break-words">{n.label}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-xs">
        {n.type === "execution" ? <RunStatus status={n.status} /> : <Badge variant="outline" className="text-[10px] font-normal">{n.status}</Badge>}
        {n.status === "deleted" ? (
          <p className="text-muted-foreground">This input was deleted; its identity is kept from the approval that bound it.</p>
        ) : null}
        <dl className="grid grid-cols-2 gap-x-2 gap-y-1">
          {n.type === "dataset" ? (
            <>
              <dt className="text-muted-foreground">Rows</dt>
              <dd>{count(m.rows as number | null)}</dd>
              <dt className="text-muted-foreground">Columns</dt>
              <dd>{count(m.columns as number | null)}</dd>
              <dt className="text-muted-foreground">Checksum</dt>
              <dd className="truncate font-mono" title={String(m.checksum ?? "")}>{String(m.checksum ?? "—").slice(0, 12)}</dd>
              <dt className="text-muted-foreground">Origin</dt>
              <dd>{m.derived ? "Saved from a run" : "Uploaded"}</dd>
            </>
          ) : null}
          {n.type === "execution" ? (
            <>
              <dt className="text-muted-foreground">Pipeline</dt>
              <dd className="truncate">{String(m.pipeline ?? "—")}</dd>
              <dt className="text-muted-foreground">Trigger</dt>
              <dd>{String(m.trigger ?? "—")}</dd>
              <dt className="text-muted-foreground">Rows in / out</dt>
              <dd>
                {count(m.input_rows as number | null)} / {count(m.output_rows as number | null)}
              </dd>
              <dt className="text-muted-foreground">Rejected</dt>
              <dd>{count(m.rejected_rows as number | null)}</dd>
              <dt className="text-muted-foreground">Duration</dt>
              <dd>{ms(m.duration_ms as number | null)}</dd>
            </>
          ) : null}
          {n.type === "version" ? (
            <>
              <dt className="text-muted-foreground">Steps</dt>
              <dd>{String(m.steps ?? "—")}</dd>
              <dt className="text-muted-foreground">Spec hash</dt>
              <dd className="truncate font-mono">{String(m.spec_hash ?? "").slice(0, 12)}</dd>
            </>
          ) : null}
          {n.type === "output" || n.type === "rejected" ? (
            <>
              <dt className="text-muted-foreground">Rows</dt>
              <dd>{count(m.rows as number | null)}</dd>
              <dt className="text-muted-foreground">Size</dt>
              <dd>{bytes(m.bytes as number | null)}</dd>
              <dt className="text-muted-foreground">Retention</dt>
              <dd>{m.retention_expired ? "Expired" : "Available"}</dd>
            </>
          ) : null}
          {n.type === "schedule" ? (
            <>
              <dt className="text-muted-foreground">Timing</dt>
              <dd>{String(m.description ?? "—")}</dd>
            </>
          ) : null}
        </dl>
        <div className="flex flex-wrap gap-2 pt-1">
          {target ? (
            <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => onRecenter(target)}>
              Re-centre here
            </Button>
          ) : null}
          {n.type === "execution" ? (
            <OpsLink tab="executions" params={{ execution: raw }} className="self-center">
              Run details
            </OpsLink>
          ) : null}
          {n.type === "dataset" && n.status !== "deleted" ? (
            <Link className="self-center underline-offset-4 hover:underline" href={`/datasets?dataset=${raw}`}>
              Open dataset
            </Link>
          ) : null}
          {n.type === "schedule" ? (
            <OpsLink tab="schedules" params={{ schedule: raw }} className="self-center">
              Open schedule
            </OpsLink>
          ) : null}
        </div>
      </CardContent>
    </Card>
  );
}

function ColumnsCard({ node }: { node: LineageNode }) {
  const m = node.meta as Record<string, unknown>;
  const raw = node.id.split(":", 2)[1];
  const [data, setData] = useState<ColumnLineage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pipelineId = node.type === "version" ? String(m.pipeline_id ?? "") : null;
  const version = node.type === "version" ? Number(m.version) : null;

  useEffect(() => {
    const c = new AbortController();
    (async () => {
      let pid = pipelineId;
      let v = version;
      let executionId: string | undefined;
      if (node.type === "execution") {
        const run = await getExecution(raw, c.signal);
        pid = run.pipeline_id;
        v = run.version;
        executionId = run.id;
      }
      if (!pid || !v) return;
      setData(await getColumnLineage(pid, v, executionId, c.signal));
    })().catch((err: unknown) => {
      if (!c.signal.aborted) setError(err instanceof Error ? err.message : "Could not load column lineage.");
    });
    return () => c.abort();
  }, [node.id, node.type, raw, pipelineId, version]);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Column lineage</CardTitle>
        <CardDescription>
          Derived from the plan&apos;s allowlisted operations; observed columns come from the run&apos;s verified output.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <ErrorNote message={error} />
        {data ? (
          <>
            {!data.planned.complete ? (
              <p className="text-xs">Incomplete: unsupported operations {data.planned.unsupported_ops.join(", ")}.</p>
            ) : null}
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Output column</TableHead>
                  <TableHead>From</TableHead>
                  <TableHead>Transformations</TableHead>
                  {data.observed ? <TableHead className="text-right">Empty values</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.planned.outputs.map((o) => (
                  <TableRow key={o.column}>
                    <TableCell className="font-mono text-xs">
                      {o.column} <span className="text-muted-foreground">({o.type})</span>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{o.source}</TableCell>
                    <TableCell className="text-xs">
                      {o.transformations.length ? o.transformations.map((t) => `${t.step_id}: ${t.effect}`).join("; ") : "unchanged"}
                    </TableCell>
                    {data.observed ? (
                      <TableCell className="text-right text-xs tabular-nums">{count(data.observed.output_null_counts?.[o.column] ?? null)}</TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {data.planned.removed.length ? (
              <p className="text-xs">
                <span className="text-muted-foreground">Removed: </span>
                {data.planned.removed.map((r) => `${r.column} (${r.step_id})`).join(", ")}
              </p>
            ) : null}
            {data.planned.row_effects.length ? (
              <ul className="text-muted-foreground space-y-0.5 text-xs">
                {data.planned.row_effects.map((r) => (
                  <li key={r.step_id}>
                    <span className="font-mono">{r.step_id}</span>: {r.effect} ({r.columns.join(", ")})
                  </li>
                ))}
              </ul>
            ) : null}
            {data.observed ? (
              <p className="text-xs">
                {data.observed.output_header_verified
                  ? "The run's output header matches the planned columns."
                  : data.observed.output_columns
                    ? "The run's output header differs from the planned columns."
                    : "The run has no verified output to compare."}
              </p>
            ) : null}
          </>
        ) : !error ? (
          <p className="text-muted-foreground text-sm">Loading…</p>
        ) : null}
      </CardContent>
    </Card>
  );
}
