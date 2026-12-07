"use client";

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import {
  ArrowRightLeft,
  BookOpen,
  CircleAlert,
  Columns3,
  Copy as CopyIcon,
  Database,
  Eraser,
  Expand,
  Filter,
  HardDriveDownload,
  ListChecks,
  Maximize2,
  Minus,
  MousePointerClick,
  Plus,
  Scissors,
  ShieldCheck,
  Shrink,
  SquareDashed,
  TextCursorInput,
  type LucideIcon,
} from "lucide-react";

import type { PipelineSpec, SpecStep } from "@/lib/api/pipelines";
import { policyInfo } from "@/lib/quality";
import { cn } from "@/lib/utils";

import type { StepPolicyBadge } from "./pipeline-result";
import { describeStep, OP_LABELS } from "./steps";

export { OP_LABELS };

type Category = "shape" | "clean" | "validate";

const OP_META: Record<string, { icon: LucideIcon; category: Category }> = {
  select_columns: { icon: Columns3, category: "shape" },
  rename_columns: { icon: TextCursorInput, category: "shape" },
  remove_duplicates: { icon: CopyIcon, category: "clean" },
  handle_missing: { icon: SquareDashed, category: "clean" },
  cast_types: { icon: ArrowRightLeft, category: "clean" },
  trim_whitespace: { icon: Eraser, category: "clean" },
  filter_rows: { icon: Filter, category: "clean" },
  validate_not_null: { icon: ShieldCheck, category: "validate" },
  validate_range: { icon: ShieldCheck, category: "validate" },
  validate_unique: { icon: ShieldCheck, category: "validate" },
  validate_allowed_values: { icon: ListChecks, category: "validate" },
};

const CATEGORY_STYLE: Record<Category | "io", { tile: string; label: string }> = {
  io: { tile: "bg-signal/12 text-signal ring-signal/25", label: "Input / output" },
  shape: { tile: "bg-primary/10 text-primary ring-primary/20", label: "Shape" },
  clean: { tile: "bg-[oklch(0.65_0.15_300/0.12)] text-[oklch(0.5_0.17_300)] ring-[oklch(0.6_0.15_300/0.25)] dark:text-[oklch(0.78_0.12_300)]", label: "Clean" },
  validate: { tile: "bg-success/12 text-success ring-success/25", label: "Validate" },
};

// ----------------------------------------------------------------------------- schema flow

export interface StepImpact {
  step: SpecStep;
  index: number;
  before: string[];
  after: string[];
  dropped: string[];
  renamed: [string, string][];
  typeChanges: [string, string, string][];
  /** Consequences the reviewer should see before approval: rows or values that may be lost. */
  loss: { level: "rows" | "columns" | "values" | "stop"; text: string }[];
  /** What happens to a row or value that fails this step. */
  outcome: string | null;
}

function columnsOf(p: Record<string, unknown>, key = "columns"): string[] {
  const v = p[key];
  return Array.isArray(v) ? v.map(String) : [];
}

const OUTCOME_TEXT: Record<string, string> = {
  reject_row: "Failing rows are rejected (kept in the rejected-records file)",
  fail_pipeline: "The run stops on the first failure",
  set_null: "Values that cannot be converted become null",
};

/**
 * Follows column names and types through the plan, exactly as the compiler does for the
 * allowlisted operations: only select_columns and rename_columns change the column set and only
 * cast_types changes types. Nothing is inferred from data.
 */
export function analyseFlow(spec: PipelineSpec): StepImpact[] {
  let cols = spec.schema.columns.map((c) => c.name);
  const types = new Map(spec.schema.columns.map((c) => [c.name, c.type]));
  return spec.steps.map((step, index) => {
    const p = step.params;
    const before = cols;
    let after = cols;
    const renamed: [string, string][] = [];
    const typeChanges: [string, string, string][] = [];
    const loss: StepImpact["loss"] = [];
    let outcome: string | null = null;
    switch (step.op) {
      case "select_columns":
        after = columnsOf(p);
        break;
      case "rename_columns": {
        const mapping = (p.mapping as Record<string, string>) ?? {};
        after = cols.map((c) => mapping[c] ?? c);
        for (const [a, b] of Object.entries(mapping)) {
          renamed.push([a, b]);
          if (types.has(a)) {
            types.set(b, types.get(a) as string);
            types.delete(a);
          }
        }
        break;
      }
      case "cast_types": {
        for (const [c, t] of Object.entries((p.casts as Record<string, string>) ?? {})) {
          typeChanges.push([c, types.get(c) ?? "unknown", t]);
          types.set(c, t);
        }
        const onError = String(p.on_error ?? "reject_row");
        outcome = OUTCOME_TEXT[onError] ?? onError;
        if (onError === "set_null") loss.push({ level: "values", text: "Unconvertible values become null" });
        if (onError === "reject_row") loss.push({ level: "rows", text: "Rows that fail conversion are rejected" });
        if (onError === "fail_pipeline") loss.push({ level: "stop", text: "Any unconvertible value stops the run" });
        break;
      }
      case "filter_rows":
        loss.push({ level: "rows", text: "Rows that do not match are removed" });
        break;
      case "remove_duplicates":
        loss.push({ level: "rows", text: "Duplicate rows are removed" });
        break;
      case "handle_missing":
        if (p.strategy === "drop_row") loss.push({ level: "rows", text: "Rows with missing values are removed" });
        else loss.push({ level: "values", text: "Missing values are filled" });
        break;
      default:
        if (step.op.startsWith("validate_")) {
          const onFailure = String(p.on_failure ?? "reject_row");
          outcome = OUTCOME_TEXT[onFailure] ?? onFailure;
          if (onFailure === "fail_pipeline") loss.push({ level: "stop", text: "A failing row stops the run" });
          else if (onFailure === "reject_row") loss.push({ level: "rows", text: "Failing rows are rejected" });
        }
    }
    const dropped = before.filter((c) => !after.includes(c) && !renamed.some(([a]) => a === c));
    if (dropped.length) loss.unshift({ level: "columns", text: `Drops ${dropped.length} column${dropped.length === 1 ? "" : "s"}` });
    cols = after;
    return { step, index, before, after, dropped, renamed, typeChanges, loss, outcome };
  });
}

function outputLabel(spec: PipelineSpec): string {
  return spec.output.type === "managed_dataset"
    ? `New workspace dataset "${spec.output.dataset_name}"`
    : `Postgres ${spec.output.connection_id}: ${spec.output.schema}.${spec.output.table} (${spec.output.mode})`;
}

export function qualityLabel(spec: PipelineSpec): string {
  return "max_rejected_ratio" in spec.quality
    ? `fails above ${(spec.quality.max_rejected_ratio * 100).toFixed(2)}% rejected rows (spec 1.0)`
    : (policyInfo(spec.quality.failure_policy)?.label ?? spec.quality.failure_policy) +
        (spec.quality.rejection_threshold_percent != null ? ` (${spec.quality.rejection_threshold_percent}%)` : "");
}

// ------------------------------------------------------------------------------- canvas

const NODE_W = 276;
const GAP = 64;
const PAD = 28;
/** Initial row-height estimate; replaced by the measured height once the workflow has rendered. */
const ROW_H_EST = 215;
const ROW_GAP = 56;
const PAD_TOP = 44;
/** Automatic fitting never shrinks below this; the Fit button may go further on request. */
const AUTO_MIN_ZOOM = 0.75;
const FIT_MIN_ZOOM = 0.5;

function Connector({ count, lossy }: { count: number; lossy: boolean }) {
  return (
    <div className="relative flex shrink-0 items-center" style={{ width: GAP }} aria-hidden>
      <svg width={GAP} height="24" className="overflow-visible">
        <line x1="0" y1="12" x2={GAP - 6} y2="12" stroke="var(--border)" strokeWidth="2" />
        <line
          x1="0"
          y1="12"
          x2={GAP - 6}
          y2="12"
          stroke={lossy ? "var(--warning)" : "var(--signal)"}
          strokeWidth="2"
          strokeDasharray="4 4"
          className="animate-flow"
        />
        <path d={`M${GAP - 8} 7 L${GAP - 1} 12 L${GAP - 8} 17`} fill="none" stroke={lossy ? "var(--warning)" : "var(--signal)"} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <span className="bg-card text-muted-foreground absolute -top-1 left-1/2 -translate-x-1/2 -translate-y-full rounded-full border px-1.5 py-px text-[10px] font-medium whitespace-nowrap tabular-nums">
        {count} col{count === 1 ? "" : "s"}
      </span>
    </div>
  );
}

/** Connects the last node of one row to the first node of the next row. */
function WrapConnector({ fromCol, width, count }: { fromCol: number; width: number; count: number }) {
  const x1 = fromCol * (NODE_W + GAP) + NODE_W / 2;
  const x2 = NODE_W / 2;
  const mid = ROW_GAP / 2;
  const d = `M${x1} 0 V${mid - 8} Q${x1} ${mid} ${x1 - 8} ${mid} H${x2 + 8} Q${x2} ${mid} ${x2} ${mid + 8} V${ROW_GAP - 2}`;
  return (
    <div className="relative" style={{ width, height: ROW_GAP }} aria-hidden>
      <svg width={width} height={ROW_GAP} className="overflow-visible">
        <path d={d} fill="none" stroke="var(--border)" strokeWidth="2" />
        <path d={d} fill="none" stroke="var(--signal)" strokeWidth="2" strokeDasharray="4 4" className="animate-flow" />
        <path d={`M${x2 - 5} ${ROW_GAP - 8} L${x2} ${ROW_GAP - 1} L${x2 + 5} ${ROW_GAP - 8}`} fill="none" stroke="var(--signal)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <span
        className="bg-card text-muted-foreground absolute top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-full border px-1.5 py-px text-[10px] font-medium whitespace-nowrap tabular-nums"
        style={{ left: (x1 + x2) / 2 }}
      >
        {count} col{count === 1 ? "" : "s"}
      </span>
    </div>
  );
}

function NodeShell({
  selected,
  onSelect,
  children,
  label,
  className,
}: {
  selected: boolean;
  onSelect?: () => void;
  children: React.ReactNode;
  label: string;
  className?: string;
}) {
  return (
    <div
      role={onSelect ? "button" : undefined}
      tabIndex={onSelect ? 0 : undefined}
      aria-pressed={onSelect ? selected : undefined}
      aria-label={onSelect ? label : undefined}
      onClick={onSelect}
      onKeyDown={(e) => {
        if (onSelect && (e.key === "Enter" || e.key === " ")) {
          e.preventDefault();
          onSelect();
        }
      }}
      style={{ width: NODE_W }}
      className={cn(
        "bg-card relative flex shrink-0 flex-col rounded-xl border p-4 text-left transition-[box-shadow,border-color,transform] duration-200",
        "focus-visible:ring-ring/50 outline-none focus-visible:ring-3",
        onSelect && "cursor-pointer hover:-translate-y-0.5 hover:shadow-raised",
        selected ? "border-primary ring-primary/25 shadow-raised ring-3" : "shadow-card",
        className,
      )}
    >
      {children}
    </div>
  );
}

/** Nodes per row and zoom for a box, keeping nodes readable and avoiding horizontal scrolling. */
function layoutFor(n: number, boxW: number, zoom: number): number {
  if (!boxW) return n;
  const fit = Math.floor((boxW / zoom - 2 * PAD + GAP) / (NODE_W + GAP));
  const perRow = Math.max(1, Math.min(n, fit));
  const rows = Math.ceil(n / perRow);
  return Math.ceil(n / rows); // balance rows: 7 nodes on 2 rows -> 4 + 3, not 6 + 1
}

/** Rendered height of the wrapped workflow at a zoom. */
function contentHeight(n: number, boxW: number, rowH: number, z: number): number {
  const rows = Math.ceil(n / layoutFor(n, boxW, z));
  return (rows * rowH + (rows - 1) * ROW_GAP + PAD_TOP + PAD) * z;
}

/** Largest zoom (up to 100%) at which the wrapped workflow fits the box; never below `min`. */
function chooseZoom(n: number, boxW: number, boxH: number, rowH: number, min: number): number {
  if (!boxW || !boxH) return 1;
  for (let z = 1; z >= min - 1e-9; z = +(z - 0.01).toFixed(2)) {
    if (contentHeight(n, boxW, rowH, z) <= boxH) return z;
  }
  return min;
}

function subscribeResize(onChange: () => void) {
  window.addEventListener("resize", onChange);
  return () => window.removeEventListener("resize", onChange);
}

export function WorkflowCanvas({
  spec,
  citedSteps,
  selected,
  onSelect,
  inspector,
}: {
  spec: PipelineSpec;
  citedSteps: Map<string, StepPolicyBadge[]>;
  selected: string | null;
  onSelect: (stepId: string | null) => void;
  /** Details for the selected node, shown in a drawer over the canvas so the canvas keeps its size. */
  inspector?: React.ReactNode;
}) {
  const flow = useMemo(() => analyseFlow(spec), [spec]);
  const frameRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  // null = automatic fit to the available space; a number = the user's chosen zoom.
  const [manualZoom, setManualZoom] = useState<number | null>(null);
  const [fitMin, setFitMin] = useState(AUTO_MIN_ZOOM);
  const [fullscreen, setFullscreen] = useState(false);
  const [rowH, setRowH] = useState(ROW_H_EST);
  const listRef = useRef<HTMLOListElement>(null);
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const inputCols = spec.schema.columns.length;
  const n = flow.length + 2;

  useEffect(() => {
    const el = scrollRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement === frameRef.current);
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);

  // Height: about 62% of the viewport; grows up to 75% when that avoids scrolling inside the canvas
  // at a readable zoom. Full screen uses the whole screen.
  const vh = useSyncExternalStore(subscribeResize, () => window.innerHeight, () => 900);
  const baseH = Math.min(896, Math.max(400, Math.round(vh * 0.62)));
  const capH = Math.max(baseH, Math.round(vh * 0.75));
  const fitH = fullscreen ? box.h : capH;
  const zoom = manualZoom ?? chooseZoom(n, box.w, fitH, rowH, fitMin);
  const canvasH = Math.min(capH, Math.max(baseH, Math.ceil(contentHeight(n, box.w, rowH, zoom)) + 2));
  const perRow = layoutFor(n, box.w, zoom);

  // Calibrate the row-height estimate from the rendered rows (unscaled), so fitting uses real sizes.
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const rowsEls = [...list.querySelectorAll<HTMLElement>("[data-row]")];
    if (!rowsEls.length) return;
    const tallest = Math.max(...rowsEls.map((r) => r.getBoundingClientRect().height)) / zoom;
    if (tallest > 0 && Math.abs(tallest - rowH) > 6) setRowH(Math.round(tallest));
  }, [zoom, rowH, perRow, spec]);
  const setZoom = (next: (z: number) => number) => setManualZoom(next(zoom));
  const fit = useCallback(() => {
    setFitMin(FIT_MIN_ZOOM);
    setManualZoom(null);
    scrollRef.current?.scrollTo({ left: 0, top: 0 });
  }, []);
  const toggleFullscreen = () => {
    const el = frameRef.current;
    if (!el) return;
    if (document.fullscreenElement) void document.exitFullscreen();
    else void el.requestFullscreen?.().catch(() => undefined);
  };

  // Every node in reading order, with the column count flowing into it.
  const nodes: { key: string; inCols: number | null; render: () => React.ReactNode }[] = [
    {
      key: "__source",
      inCols: null,
      render: () => (
        <NodeShell selected={selected === "__source"} onSelect={() => onSelect("__source")} label="Source">
          <div className="flex items-center gap-2.5">
            <span className={cn("flex size-9 items-center justify-center rounded-lg ring-1", CATEGORY_STYLE.io.tile)}>
              <Database className="size-4" aria-hidden />
            </span>
            <span className="min-w-0">
              <span className="eyebrow block">Input</span>
              <span className="block text-[15px] font-semibold">{spec.source.type === "csv" ? "Read dataset" : "Schema-only source"}</span>
            </span>
          </div>
          <p className="text-muted-foreground mt-3 text-[13px] leading-relaxed break-words">
            {spec.schema.columns.length} columns ·{" "}
            {spec.source.type === "csv"
              ? `CSV · dataset ${spec.source.dataset_id.slice(0, 8)}…`
              : `${spec.source.schema_name} · ${spec.source.origin === "metadata_file" ? "metadata file" : "manual schema"} · must be bound to a dataset before execution`}
          </p>
        </NodeShell>
      ),
    },
    ...flow.map((impact) => ({
      key: impact.step.id,
      inCols: impact.before.length,
      render: () => {
        const { step, index } = impact;
        const meta = OP_META[step.op] ?? { icon: CircleAlert, category: "clean" as Category };
        const Icon = meta.icon;
        const badges = citedSteps.get(step.id) ?? [];
        return (
          <NodeShell
            selected={selected === step.id}
            onSelect={() => onSelect(selected === step.id ? null : step.id)}
            label={`Step ${index + 1}: ${OP_LABELS[step.op] ?? step.op} (${step.id})`}
            className="animate-fade-up"
          >
            <div className="flex items-center gap-2.5" style={{ animationDelay: `${index * 40}ms` }}>
              <span className={cn("flex size-9 shrink-0 items-center justify-center rounded-lg ring-1", CATEGORY_STYLE[meta.category].tile)}>
                <Icon className="size-4" aria-hidden />
              </span>
              <span className="min-w-0 flex-1">
                <span className="eyebrow block">Step {index + 1}</span>
                <span className="block truncate text-[15px] font-semibold">{OP_LABELS[step.op] ?? step.op}</span>
              </span>
            </div>
            <code className="text-muted-foreground mt-2.5 block truncate text-xs">{step.id}</code>
            <p className="text-foreground/80 mt-1.5 line-clamp-3 text-[13px] leading-relaxed break-words">{describeStep(step)}</p>
            {badges.length || impact.loss.length ? (
              <div className="mt-3 flex flex-wrap gap-1">
                {badges.map((b) => (
                  <span
                    key={b.sourceId}
                    title={b.requirements.join(" · ")}
                    className="bg-primary/8 text-primary ring-primary/20 inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium ring-1"
                  >
                    <BookOpen className="size-3" aria-hidden /> Policy {b.sourceId}
                    {b.requirements.length > 1 ? ` ×${b.requirements.length}` : ""}
                  </span>
                ))}
                {impact.loss.slice(0, 2).map((l) => (
                  <span
                    key={l.text}
                    className={cn(
                      "inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium ring-1",
                      l.level === "stop" ? "bg-destructive/8 text-destructive ring-destructive/20" : l.level === "columns" || l.level === "rows" ? "bg-warning/12 text-[oklch(0.5_0.13_65)] ring-warning/30 dark:text-warning" : "bg-muted text-muted-foreground ring-border",
                    )}
                  >
                    {l.level === "columns" ? <Scissors className="size-3" aria-hidden /> : <CircleAlert className="size-3" aria-hidden />}
                    {l.text}
                  </span>
                ))}
              </div>
            ) : null}
            <div className="flex-1" />
            <div className="text-muted-foreground mt-3 flex items-center gap-1.5 border-t pt-2.5 text-xs tabular-nums">
              <Columns3 className="size-3" aria-hidden />
              {impact.before.length === impact.after.length ? `${impact.after.length} columns` : `${impact.before.length} → ${impact.after.length} columns`}
              {impact.typeChanges.length ? ` · ${impact.typeChanges.length} type change(s)` : ""}
            </div>
          </NodeShell>
        );
      },
    })),
    {
      key: "__output",
      inCols: flow.length ? flow[flow.length - 1].after.length : inputCols,
      render: () => (
        <NodeShell selected={selected === "__output"} onSelect={() => onSelect("__output")} label="Output">
          <div className="flex items-center gap-2.5">
            <span className={cn("flex size-9 items-center justify-center rounded-lg ring-1", CATEGORY_STYLE.io.tile)}>
              <HardDriveDownload className="size-4" aria-hidden />
            </span>
            <span className="min-w-0">
              <span className="eyebrow block">Output</span>
              <span className="block text-[15px] font-semibold">Write output</span>
            </span>
          </div>
          <p className="text-muted-foreground mt-3 text-[13px] leading-relaxed break-words">
            {outputLabel(spec)}
            {" · "}
            {qualityLabel(spec)}
          </p>
        </NodeShell>
      ),
    },
  ];
  const rows: (typeof nodes)[] = [];
  for (let i = 0; i < nodes.length; i += perRow) rows.push(nodes.slice(i, i + perRow));
  const rowWidth = perRow * NODE_W + (perRow - 1) * GAP;

  return (
    <div
      ref={frameRef}
      className={cn("bg-canvas relative flex flex-col overflow-hidden border", fullscreen ? "h-screen w-screen" : "rounded-xl")}
      onKeyDown={(e) => {
        if (e.key === "Escape" && selected && !document.fullscreenElement) onSelect(null);
      }}
    >
      <div className="absolute top-3.5 left-4 z-10 flex items-center gap-3">
        {(["io", "shape", "clean", "validate"] as const).map((c) => (
          <span key={c} className="text-muted-foreground hidden items-center gap-1.5 text-[11px] font-medium sm:inline-flex">
            <span className={cn("size-2.5 rounded-sm ring-1", CATEGORY_STYLE[c].tile)} aria-hidden />
            {CATEGORY_STYLE[c].label}
          </span>
        ))}
      </div>
      <div className="glass shadow-card absolute top-2.5 right-2.5 z-20 flex items-center rounded-lg border p-0.5">
        <button type="button" onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.1).toFixed(2)))} className="hover:bg-muted rounded-md p-1.5" aria-label="Zoom out">
          <Minus className="size-3.5" aria-hidden />
        </button>
        <button type="button" onClick={() => setManualZoom(1)} className="hover:bg-muted min-w-11 rounded-md px-1 py-1 text-[11px] font-medium tabular-nums" aria-label="Reset zoom to 100%">
          {Math.round(zoom * 100)}%
        </button>
        <button type="button" onClick={() => setZoom((z) => Math.min(1.4, +(z + 0.1).toFixed(2)))} className="hover:bg-muted rounded-md p-1.5" aria-label="Zoom in">
          <Plus className="size-3.5" aria-hidden />
        </button>
        <span className="bg-border mx-0.5 h-4 w-px" aria-hidden />
        <button type="button" onClick={fit} className="hover:bg-muted rounded-md p-1.5" aria-label="Fit workflow to view" title="Fit to view">
          <Maximize2 className="size-3.5" aria-hidden />
        </button>
        <button
          type="button"
          onClick={toggleFullscreen}
          className="hover:bg-muted rounded-md p-1.5"
          aria-label={fullscreen ? "Exit full screen" : "Full screen"}
          aria-pressed={fullscreen}
          title={fullscreen ? "Exit full screen" : "Full screen"}
        >
          {fullscreen ? <Shrink className="size-3.5" aria-hidden /> : <Expand className="size-3.5" aria-hidden />}
        </button>
      </div>
      <div
        ref={scrollRef}
        className={cn(
          "min-h-0 cursor-grab overflow-auto active:cursor-grabbing",
          fullscreen && "flex-1",
        )}
        style={fullscreen ? undefined : { height: canvasH }}
        onPointerDown={(e) => {
          if ((e.target as HTMLElement).closest("[role=button]")) return;
          const el = scrollRef.current;
          if (!el) return;
          drag.current = { x: e.clientX, y: e.clientY, left: el.scrollLeft, top: el.scrollTop };
        }}
        onPointerMove={(e) => {
          const el = scrollRef.current;
          if (!drag.current || !el) return;
          el.scrollLeft = drag.current.left - (e.clientX - drag.current.x);
          el.scrollTop = drag.current.top - (e.clientY - drag.current.y);
        }}
        onPointerUp={() => (drag.current = null)}
        onPointerLeave={() => (drag.current = null)}
        onClick={(e) => {
          if (e.target === e.currentTarget || (e.target as HTMLElement).dataset.canvas) onSelect(null);
        }}
      >
        {/* Centred when it fits; margin-auto centring keeps every edge reachable when it does not. */}
        <div data-canvas="1" className="flex min-h-full w-max min-w-full">
          <div data-canvas="1" className="m-auto" style={{ zoom, padding: `${PAD_TOP}px ${PAD}px ${PAD}px` }}>
            <ol ref={listRef} className="contents" aria-label="Workflow steps">
              {rows.map((row, r) => (
                <li key={row[0].key} className="contents">
                  {r > 0 ? <WrapConnector fromCol={rows[r - 1].length - 1} width={rowWidth} count={row[0].inCols ?? inputCols} /> : null}
                  <div data-row="1" className="flex items-stretch">
                    {row.map((node, c) => (
                      <div key={node.key} className="contents">
                        {c > 0 && node.inCols !== null ? <Connector count={node.inCols} lossy={false} /> : null}
                        {node.render()}
                      </div>
                    ))}
                  </div>
                </li>
              ))}
            </ol>
          </div>
        </div>
      </div>
      {inspector ? (
        <div
          role="dialog"
          aria-label="Node details"
          className="bg-card shadow-raised animate-in fade-in slide-in-from-right-4 absolute top-14 right-2.5 bottom-11 z-10 w-[min(24rem,calc(100%-1.25rem))] overflow-y-auto rounded-xl border p-4 duration-200 motion-reduce:animate-none"
        >
          {inspector}
        </div>
      ) : null}
      <p className="text-muted-foreground flex items-center gap-1.5 border-t px-4 py-2 text-[11px]">
        <MousePointerClick className="size-3" aria-hidden />
        Read-only view of this immutable version. Select a step to inspect it; drag the background to pan; Esc closes details. Change the plan with a revision.
      </p>
    </div>
  );
}
