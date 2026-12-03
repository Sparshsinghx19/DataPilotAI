"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/* Hand-rolled SVG charts for the Operations Center (no chart dependency). Thin marks, rounded
   data ends at the baseline, 2px surface gaps between stacked segments, recessive grid, a hover
   layer on every mark, a legend for multi-series charts and a table view for each chart. */

/** Width of the element the returned callback ref is attached to; re-measures when the element
 * appears later (charts mount empty, then data arrives) or resizes. */
function useWidth(fallback = 640): [(el: HTMLDivElement | null) => void, number] {
  const [width, setWidth] = useState(fallback);
  const observer = useRef<ResizeObserver | null>(null);
  const ref = useCallback((el: HTMLDivElement | null) => {
    observer.current?.disconnect();
    observer.current = null;
    if (!el || typeof ResizeObserver === "undefined") return;
    const w = Math.floor(el.getBoundingClientRect().width);
    if (w > 0) setWidth(w);
    observer.current = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect.width;
      if (next && next > 0) setWidth(Math.floor(next));
    });
    observer.current.observe(el);
  }, []);
  useEffect(() => () => observer.current?.disconnect(), []);
  return [ref, width];
}

function niceMax(value: number): number {
  if (value <= 0) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(value)));
  for (const step of [1, 2, 2.5, 5, 10]) {
    if (step * exp >= value) return step * exp;
  }
  return 10 * exp;
}

export interface Segment {
  key: string;
  label: string;
  color: string;
}

export function Legend({ items }: { items: Segment[] }) {
  return (
    <ul className="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 text-xs" aria-label="Legend">
      {items.map((s) => (
        <li key={s.key} className="flex items-center gap-1.5">
          <span className="inline-block size-2.5 rounded-[3px]" style={{ background: s.color }} aria-hidden />
          {s.label}
        </li>
      ))}
    </ul>
  );
}

function ChartFrame({
  title,
  legend,
  table,
  children,
  empty,
}: {
  title: string;
  legend?: ReactNode;
  table: ReactNode;
  children: ReactNode;
  empty?: string | null;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <figure className="space-y-3">
      <figcaption className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">{title}</span>
        <div className="flex items-center gap-3">
          {legend}
          {!empty ? (
            <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => setAsTable((v) => !v)}>
              {asTable ? "Show chart" : "Show table"}
            </Button>
          ) : null}
        </div>
      </figcaption>
      {empty ? (
        <p className="text-muted-foreground rounded-md border border-dashed px-4 py-10 text-center text-sm">{empty}</p>
      ) : asTable ? (
        <div className="max-h-72 overflow-auto rounded-md border">{table}</div>
      ) : (
        children
      )}
    </figure>
  );
}

function Tip({ x, y, width, children }: { x: number; y: number; width: number; children: ReactNode }) {
  const left = Math.min(Math.max(x - 90, 0), Math.max(width - 180, 0));
  return (
    <div
      role="status"
      className="bg-popover text-popover-foreground pointer-events-none absolute z-10 w-[180px] rounded-md border px-2.5 py-2 text-xs shadow-md"
      style={{ left, top: Math.max(y - 8, 0), transform: "translateY(-100%)" }}
    >
      {children}
    </div>
  );
}

// --------------------------------------------------------------------------- stacked bars

export interface StackedDatum {
  key: string;
  label: string;
  values: Record<string, number>;
}

export function StackedBars({
  title,
  data,
  segments,
  height = 200,
  empty,
}: {
  title: string;
  data: StackedDatum[];
  segments: Segment[];
  height?: number;
  empty?: string | null;
}) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const pad = { top: 8, right: 8, bottom: 22, left: 36 };
  const plotW = Math.max(width - pad.left - pad.right, 10);
  const plotH = height - pad.top - pad.bottom;
  const totals = data.map((d) => segments.reduce((sum, s) => sum + (d.values[s.key] ?? 0), 0));
  const max = niceMax(Math.max(0, ...totals));
  const slot = plotW / Math.max(data.length, 1);
  const barW = Math.max(Math.min(slot - 2, 28), 2);
  const y = (v: number) => (v / max) * plotH;
  const ticks = [0, max / 2, max];
  const labelEvery = Math.max(1, Math.ceil(data.length / Math.max(Math.floor(plotW / 70), 1)));
  const isEmpty = empty ?? (totals.every((t) => t === 0) ? "No runs in this period." : null);

  const table = (
    <table className="w-full text-xs">
      <thead className="bg-muted/50 sticky top-0">
        <tr>
          <th className="px-2 py-1.5 text-left font-medium">Period</th>
          {segments.map((s) => (
            <th key={s.key} className="px-2 py-1.5 text-right font-medium">
              {s.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {data.map((d) => (
          <tr key={d.key} className="border-t">
            <td className="px-2 py-1">{d.label}</td>
            {segments.map((s) => (
              <td key={s.key} className="px-2 py-1 text-right tabular-nums">
                {d.values[s.key] ?? 0}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <ChartFrame title={title} legend={<Legend items={segments} />} table={table} empty={isEmpty}>
      <div ref={ref} className="relative w-full" onMouseLeave={() => setHover(null)}>
        <svg width={width} height={height} role="img" aria-label={title} className="block">
          {ticks.map((t) => (
            <g key={t}>
              <line
                x1={pad.left}
                x2={pad.left + plotW}
                y1={pad.top + plotH - y(t)}
                y2={pad.top + plotH - y(t)}
                stroke={t === 0 ? "var(--viz-axis)" : "var(--viz-grid)"}
                strokeWidth={1}
              />
              <text
                x={pad.left - 6}
                y={pad.top + plotH - y(t)}
                textAnchor="end"
                dominantBaseline="middle"
                className="fill-muted-foreground text-[10px] tabular-nums"
              >
                {Number.isInteger(t) ? t : t.toFixed(1)}
              </text>
            </g>
          ))}
          {data.map((d, i) => {
            const x = pad.left + i * slot + (slot - barW) / 2;
            let base = pad.top + plotH;
            const visible = segments.filter((s) => (d.values[s.key] ?? 0) > 0);
            return (
              <g key={d.key}>
                {visible.map((s, j) => {
                  const h = y(d.values[s.key] ?? 0);
                  const top = j === visible.length - 1;
                  const gap = j > 0 ? 2 : 0;
                  const rectH = Math.max(h - gap, 1);
                  base -= h;
                  const r = top ? Math.min(4, barW / 2, rectH) : 0;
                  const yTop = base;
                  return (
                    <path
                      key={s.key}
                      d={roundedTop(x, yTop, barW, rectH, r)}
                      fill={s.color}
                      opacity={hover === null || hover === i ? 1 : 0.45}
                    />
                  );
                })}
                <rect
                  x={pad.left + i * slot}
                  y={pad.top}
                  width={slot}
                  height={plotH}
                  fill="transparent"
                  onMouseEnter={() => setHover(i)}
                  onFocus={() => setHover(i)}
                  tabIndex={-1}
                />
                {i % labelEvery === 0 ? (
                  <text
                    x={pad.left + i * slot + slot / 2}
                    y={height - 6}
                    textAnchor="middle"
                    className="fill-muted-foreground text-[10px]"
                  >
                    {d.label}
                  </text>
                ) : null}
              </g>
            );
          })}
        </svg>
        {hover !== null && data[hover] ? (
          <Tip x={pad.left + hover * slot + slot / 2} y={pad.top + plotH - y(totals[hover])} width={width}>
            <p className="mb-1 font-medium">{data[hover].label}</p>
            {segments.map((s) => (
              <p key={s.key} className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5">
                  <span className="inline-block size-2 rounded-[2px]" style={{ background: s.color }} aria-hidden />
                  {s.label}
                </span>
                <span className="tabular-nums">{data[hover].values[s.key] ?? 0}</span>
              </p>
            ))}
          </Tip>
        ) : null}
      </div>
    </ChartFrame>
  );
}

function roundedTop(x: number, y: number, w: number, h: number, r: number): string {
  if (r <= 0) return `M${x},${y}h${w}v${h}h${-w}Z`;
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

// ---------------------------------------------------------------------------------- line

export interface LinePoint {
  key: string;
  at: Date;
  value: number | null;
  label: string;
  detail?: ReactNode;
}

export function LineChart({
  title,
  points,
  format,
  height = 200,
  color = "var(--viz-series-1)",
  empty,
  threshold,
}: {
  title: string;
  points: LinePoint[];
  format: (v: number) => string;
  height?: number;
  color?: string;
  empty?: string | null;
  /** Optional reference line (e.g. a monitoring rule threshold), drawn dashed and labelled. */
  threshold?: { value: number; label: string } | null;
}) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const pad = { top: 10, right: 12, bottom: 22, left: 48 };
  const plotW = Math.max(width - pad.left - pad.right, 10);
  const plotH = height - pad.top - pad.bottom;
  const measured = points.filter((p) => p.value !== null);
  const max = niceMax(Math.max(threshold?.value ?? 0, ...measured.map((p) => p.value as number)));
  const t0 = points.length ? points[0].at.getTime() : 0;
  const t1 = points.length ? points[points.length - 1].at.getTime() : 1;
  const span = Math.max(t1 - t0, 1);
  const x = (d: Date) => pad.left + (points.length === 1 ? plotW / 2 : ((d.getTime() - t0) / span) * plotW);
  const y = (v: number) => pad.top + plotH - (v / max) * plotH;
  const isEmpty = empty ?? (measured.length === 0 ? "No measured runs in this period." : null);

  // Unmeasured points break the line rather than being drawn as zero.
  const paths = useMemo(() => {
    const out: string[] = [];
    let cur = "";
    for (const p of points) {
      if (p.value === null) {
        if (cur) out.push(cur);
        cur = "";
        continue;
      }
      cur += `${cur ? "L" : "M"}${x(p.at).toFixed(1)},${y(p.value).toFixed(1)}`;
    }
    if (cur) out.push(cur);
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [points, width, max]);

  const nearest = (clientX: number, rect: DOMRect) => {
    const px = clientX - rect.left;
    let best = -1;
    let dist = Infinity;
    points.forEach((p, i) => {
      if (p.value === null) return;
      const d = Math.abs(x(p.at) - px);
      if (d < dist) {
        dist = d;
        best = i;
      }
    });
    return best >= 0 ? best : null;
  };

  const ticks = [0, max / 2, max];
  const table = (
    <table className="w-full text-xs">
      <thead className="bg-muted/50 sticky top-0">
        <tr>
          <th className="px-2 py-1.5 text-left font-medium">Run</th>
          <th className="px-2 py-1.5 text-right font-medium">{title}</th>
        </tr>
      </thead>
      <tbody>
        {points.map((p) => (
          <tr key={p.key} className="border-t">
            <td className="px-2 py-1">{p.label}</td>
            <td className="px-2 py-1 text-right tabular-nums">{p.value === null ? "—" : format(p.value)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <ChartFrame title={title} table={table} empty={isEmpty}>
      <div
        ref={ref}
        className="relative w-full"
        onMouseMove={(e) => setHover(nearest(e.clientX, e.currentTarget.getBoundingClientRect()))}
        onMouseLeave={() => setHover(null)}
      >
        <svg width={width} height={height} role="img" aria-label={title} className="block">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={pad.left} x2={pad.left + plotW} y1={y(t)} y2={y(t)} stroke={t === 0 ? "var(--viz-axis)" : "var(--viz-grid)"} />
              <text x={pad.left - 6} y={y(t)} textAnchor="end" dominantBaseline="middle" className="fill-muted-foreground text-[10px] tabular-nums">
                {format(t)}
              </text>
            </g>
          ))}
          {threshold ? (
            <g>
              <line
                x1={pad.left}
                x2={pad.left + plotW}
                y1={y(threshold.value)}
                y2={y(threshold.value)}
                stroke="var(--viz-critical)"
                strokeDasharray="4 4"
                strokeWidth={1}
              />
              <text x={pad.left + plotW} y={y(threshold.value) - 4} textAnchor="end" className="fill-muted-foreground text-[10px]">
                {threshold.label}
              </text>
            </g>
          ) : null}
          {paths.map((d, i) => (
            <path key={i} d={d} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          ))}
          {points.map((p) =>
            p.value === null ? null : (
              <circle key={p.key} cx={x(p.at)} cy={y(p.value)} r={4} fill={color} stroke="var(--background)" strokeWidth={2} />
            ),
          )}
          {hover !== null && points[hover]?.value !== null ? (
            <line x1={x(points[hover].at)} x2={x(points[hover].at)} y1={pad.top} y2={pad.top + plotH} stroke="var(--viz-axis)" />
          ) : null}
          {points.length > 0 ? (
            <>
              <text x={pad.left} y={height - 6} className="fill-muted-foreground text-[10px]">
                {points[0].label}
              </text>
              {points.length > 1 ? (
                <text x={pad.left + plotW} y={height - 6} textAnchor="end" className="fill-muted-foreground text-[10px]">
                  {points[points.length - 1].label}
                </text>
              ) : null}
            </>
          ) : null}
        </svg>
        {hover !== null && points[hover] && points[hover].value !== null ? (
          <Tip x={x(points[hover].at)} y={y(points[hover].value as number)} width={width}>
            <p className="font-medium">{points[hover].label}</p>
            <p className="tabular-nums">{format(points[hover].value as number)}</p>
            {points[hover].detail}
          </Tip>
        ) : null}
      </div>
    </ChartFrame>
  );
}

// ------------------------------------------------------------------------------- stat tile

export function StatTile({
  label,
  value,
  sub,
  className,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("rounded-lg border px-4 py-3", className)}>
      <p className="text-muted-foreground text-xs">{label}</p>
      <p className="mt-1 text-2xl font-semibold tracking-tight tabular-nums">{value}</p>
      {sub ? <p className="text-muted-foreground mt-0.5 text-xs">{sub}</p> : null}
    </div>
  );
}
