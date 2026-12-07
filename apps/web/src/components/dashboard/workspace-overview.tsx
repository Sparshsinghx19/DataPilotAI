"use client";

import Link from "next/link";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  BookOpen,
  CalendarClock,
  CheckCircle2,
  Circle,
  CircleAlert,
  Clock3,
  Database,
  FileSpreadsheet,
  Plus,
  ShieldCheck,
  Upload,
  Workflow,
  type LucideIcon,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { AnimatedNumber, Skeleton } from "@/components/common/feedback";
import { failureLabel, ms, pct, rangeFor, relative } from "@/components/operations/format";
import { RunStatus, SeverityBadge } from "@/components/operations/shared";
import { listDatasets } from "@/lib/api/datasets";
import { listDocuments } from "@/lib/api/knowledge";
import {
  getActivity,
  getHealth,
  getHistory,
  getOverview,
  listAlerts,
  type Activity as ActivityData,
  type Alert,
  type Health,
  type HistoryItem,
  type Overview,
} from "@/lib/api/operations";
import { listPipelines, type PipelineSummary } from "@/lib/api/pipelines";
import type { Dataset } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const noopSubscribe = () => () => undefined;

interface State {
  datasets: Dataset[] | null;
  pipelines: PipelineSummary[] | null;
  documents: { total: number; indexed: number } | null;
  overview: Overview | null;
  activity: ActivityData | null;
  history: HistoryItem[] | null;
  alerts: Alert[] | null;
  health: Health | null;
}

const EMPTY: State = {
  datasets: null,
  pipelines: null,
  documents: null,
  overview: null,
  activity: null,
  history: null,
  alerts: null,
  health: null,
};

/** Each source loads independently: one failing API leaves its tile "unavailable", not the page. */
function useWorkspaceState(): [State, Set<keyof State>] {
  const [state, setState] = useState<State>(EMPTY);
  const [failed, setFailed] = useState<Set<keyof State>>(new Set());
  useEffect(() => {
    const controller = new AbortController();
    const s = controller.signal;
    const month = rangeFor("30d");
    const load = <K extends keyof State>(key: K, p: Promise<State[K]>) =>
      p.then(
        (value) => !s.aborted && setState((prev) => ({ ...prev, [key]: value })),
        () => !s.aborted && setFailed((prev) => new Set(prev).add(key)),
      );
    load("datasets", listDatasets({ limit: 100 }, s).then((r) => r.items));
    load("pipelines", listPipelines(s).then((r) => r.items));
    load(
      "documents",
      listDocuments({ limit: 100 }, s).then((r) => ({ total: r.total, indexed: r.items.filter((d) => d.status === "indexed").length })),
    );
    load("overview", getOverview(month, s));
    load("activity", getActivity(rangeFor("30d"), s));
    load("history", getHistory({ ...month, limit: 7, sort: "created_at", order: "desc" }, s).then((r) => r.items));
    load("alerts", listAlerts({ status: "unresolved", limit: 5 }, s).then((r) => r.items));
    load("health", getHealth(s));
    return () => controller.abort();
  }, []);
  return [state, failed];
}

// ------------------------------------------------------------------------------- metric tile

function Metric({
  href,
  icon: Icon,
  label,
  value,
  sub,
  unavailable,
  accent,
  delay = 0,
}: {
  href: string;
  icon: LucideIcon;
  label: string;
  value: number | null;
  sub: React.ReactNode;
  unavailable?: boolean;
  accent?: string;
  delay?: number;
}) {
  return (
    <Link
      href={href}
      style={{ animationDelay: `${delay}ms` }}
      className="group/metric bg-card ring-foreground/[0.07] shadow-card hover:shadow-raised focus-visible:ring-ring/50 animate-fade-up relative flex flex-col gap-3 overflow-hidden rounded-xl p-4 ring-1 transition-[box-shadow,transform] duration-200 outline-none hover:-translate-y-0.5 focus-visible:ring-3"
    >
      <div className="flex items-center justify-between">
        <span className={cn("flex size-8 items-center justify-center rounded-lg", accent ?? "bg-primary/10 text-primary")}>
          <Icon className="size-4" aria-hidden />
        </span>
        <ArrowUpRight className="text-muted-foreground/50 group-hover/metric:text-foreground size-4 transition-[color,transform] group-hover/metric:translate-x-0.5 group-hover/metric:-translate-y-0.5" aria-hidden />
      </div>
      <div>
        <p className="text-muted-foreground text-[13px] font-medium">{label}</p>
        <p className="mt-0.5 text-[1.75rem] leading-none font-semibold tracking-tight">
          {unavailable ? (
            <span className="text-muted-foreground text-base font-medium">Unavailable</span>
          ) : value == null ? (
            <Skeleton className="mt-1 h-7 w-16" />
          ) : (
            <AnimatedNumber value={value} />
          )}
        </p>
        <p className="text-muted-foreground mt-1.5 truncate text-xs">{sub}</p>
      </div>
    </Link>
  );
}

// ------------------------------------------------------------------------------ run outcome

function OutcomeRing({ overview }: { overview: Overview }) {
  const done = overview.succeeded + overview.succeeded_with_warnings + overview.failed + overview.timed_out + overview.cancelled;
  const segments = [
    { key: "Succeeded", value: overview.succeeded, color: "var(--viz-good)" },
    { key: "With warnings", value: overview.succeeded_with_warnings, color: "var(--viz-warning)" },
    { key: "Failed or timed out", value: overview.failed + overview.timed_out, color: "var(--viz-critical)" },
    { key: "Cancelled", value: overview.cancelled, color: "var(--viz-neutral)" },
  ];
  const r = 52;
  const c = 2 * Math.PI * r;
  let offset = 0;
  return (
    <div className="flex items-center gap-6">
      <div className="relative size-36 shrink-0">
        <svg viewBox="0 0 128 128" className="size-full -rotate-90" role="img" aria-label={`Run outcomes over 30 days: ${segments.map((s) => `${s.key} ${s.value}`).join(", ")}`}>
          <circle cx="64" cy="64" r={r} fill="none" stroke="var(--muted)" strokeWidth="12" />
          {done > 0
            ? segments.map((s) => {
                const len = (s.value / done) * c;
                const el = (
                  <circle
                    key={s.key}
                    cx="64"
                    cy="64"
                    r={r}
                    fill="none"
                    stroke={s.color}
                    strokeWidth="12"
                    strokeDasharray={`${len} ${c - len}`}
                    strokeDashoffset={-offset}
                    className="transition-[stroke-dasharray] duration-1000 ease-out"
                  />
                );
                offset += len;
                return s.value > 0 ? el : null;
              })
            : null}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-2xl font-semibold tracking-tight">
            {overview.success_rate == null ? "—" : pct(overview.success_rate, 0)}
          </span>
          <span className="text-muted-foreground text-[11px]">success rate</span>
        </div>
      </div>
      <ul className="min-w-0 flex-1 space-y-2 text-[13px]">
        {segments.map((s) => (
          <li key={s.key} className="flex items-center gap-2">
            <span className="size-2.5 shrink-0 rounded-sm" style={{ background: s.color }} aria-hidden />
            <span className="text-muted-foreground flex-1 truncate">{s.key}</span>
            <span className="font-medium tabular-nums">{s.value.toLocaleString()}</span>
          </li>
        ))}
        <li className="text-muted-foreground border-t pt-2 text-xs">
          {overview.success_rate == null
            ? "No finished runs in the last 30 days."
            : `Rate over ${overview.success_rate_denominator.toLocaleString()} finished run(s).`}
        </li>
      </ul>
    </div>
  );
}

// ----------------------------------------------------------------------------- activity bars

function ActivityBars({ activity }: { activity: ActivityData }) {
  const points = activity.points;
  const max = Math.max(1, ...points.map((p) => p.succeeded + p.warnings + p.failed + p.cancelled + p.active));
  const total = points.reduce((n, p) => n + p.succeeded + p.warnings + p.failed + p.cancelled + p.active, 0);
  const [hover, setHover] = useState<number | null>(null);
  if (total === 0) {
    return (
      <div className="bg-canvas flex h-40 flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed text-center">
        <Activity className="text-muted-foreground/60 size-5" aria-hidden />
        <p className="text-sm font-medium">No runs in the last 30 days</p>
        <p className="text-muted-foreground text-xs">Approved pipelines you run or schedule appear here.</p>
      </div>
    );
  }
  const h = hover != null ? points[hover] : null;
  return (
    <div>
      <div className="text-muted-foreground mb-2 h-4 text-xs tabular-nums">
        {h
          ? `${new Date(h.start).toLocaleDateString(undefined, { month: "short", day: "numeric" })}: ${h.succeeded} succeeded · ${h.warnings} with warnings · ${h.failed} failed · ${h.cancelled} cancelled`
          : `${total.toLocaleString()} run(s) in ${points.length} bucket(s)${activity.truncated ? " (truncated)" : ""}`}
      </div>
      <div className="flex h-36 items-end gap-[3px]" role="img" aria-label={`Runs per period over 30 days, ${total} in total`} onMouseLeave={() => setHover(null)}>
        {points.map((p, i) => {
          const parts = [
            { v: p.failed, c: "var(--viz-critical)" },
            { v: p.warnings, c: "var(--viz-warning)" },
            { v: p.cancelled, c: "var(--viz-neutral)" },
            { v: p.active, c: "var(--viz-active)" },
            { v: p.succeeded, c: "var(--viz-good)" },
          ];
          const sum = parts.reduce((n, x) => n + x.v, 0);
          return (
            <div
              key={p.start}
              onMouseEnter={() => setHover(i)}
              className={cn("relative flex h-full flex-1 flex-col justify-end rounded-sm transition-colors", hover === i && "bg-muted/70")}
            >
              <div
                className="animate-grow-y flex origin-bottom flex-col-reverse overflow-hidden rounded-[3px]"
                style={{ height: `${(sum / max) * 100}%`, animationDelay: `${i * 12}ms` }}
              >
                {parts.map((x, j) => (x.v ? <div key={j} style={{ flexGrow: x.v, background: x.c }} /> : null))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- getting started

function GettingStarted({ datasets, pipelines, runs }: { datasets: number; pipelines: number; runs: number }) {
  const steps = [
    { done: datasets > 0, label: "Upload a dataset", hint: "Profiled on upload: schema, quality and intelligence.", href: "/datasets?upload=1", icon: Upload },
    { done: pipelines > 0, label: "Plan a pipeline", hint: "Describe the outcome; the plan uses allowlisted operations only.", href: "/pipelines?new=1", icon: Workflow },
    { done: runs > 0, label: "Validate, approve and run", hint: "Runs only after validation and your recorded approval.", href: "/pipelines", icon: ShieldCheck },
  ];
  const remaining = steps.filter((s) => !s.done).length;
  if (remaining === 0) return null;
  return (
    <section className="bg-card ring-foreground/[0.07] shadow-card animate-fade-up relative overflow-hidden rounded-xl p-5 ring-1">
      <div className="brand-gradient pointer-events-none absolute -top-24 -right-24 size-56 rounded-full opacity-[0.12] blur-3xl" aria-hidden />
      <p className="eyebrow">Get started</p>
      <h2 className="mt-1 text-lg font-semibold tracking-tight">Your path to a governed pipeline</h2>
      <p className="text-muted-foreground mt-1 text-[13px]">{3 - remaining} of 3 complete</p>
      <div className="bg-muted mt-3 h-1.5 overflow-hidden rounded-full">
        <div className="brand-gradient animate-grow-x h-full origin-left rounded-full" style={{ width: `${((3 - remaining) / 3) * 100}%` }} />
      </div>
      <ol className="mt-4 grid gap-2 md:grid-cols-3">
        {steps.map((s, i) => (
          <li key={s.label}>
            <Link
              href={s.href}
              className={cn(
                "group/step focus-visible:ring-ring/50 flex h-full items-start gap-3 rounded-lg border p-3 transition-colors outline-none focus-visible:ring-3",
                s.done ? "bg-muted/40" : "hover:border-primary/40 hover:bg-primary/[0.03]",
              )}
            >
              {s.done ? (
                <CheckCircle2 className="text-success mt-0.5 size-4 shrink-0" aria-label="Done" />
              ) : (
                <Circle className="text-muted-foreground mt-0.5 size-4 shrink-0" aria-label="Not done" />
              )}
              <span className="min-w-0">
                <span className={cn("block text-sm font-medium", s.done && "text-muted-foreground line-through decoration-1")}>
                  {i + 1}. {s.label}
                </span>
                <span className="text-muted-foreground mt-0.5 block text-xs leading-relaxed">{s.hint}</span>
              </span>
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}

// --------------------------------------------------------------------------------- panels

function Panel({
  title,
  action,
  children,
  className,
  delay = 0,
}: {
  title: string;
  action?: { label: string; href: string };
  children: React.ReactNode;
  className?: string;
  delay?: number;
}) {
  return (
    <section
      style={{ animationDelay: `${delay}ms` }}
      className={cn("bg-card ring-foreground/[0.07] shadow-card animate-fade-up flex flex-col rounded-xl ring-1", className)}
    >
      <header className="flex items-center justify-between gap-3 px-5 pt-4 pb-3">
        <h2 className="text-[15px] font-semibold tracking-tight">{title}</h2>
        {action ? (
          <Link href={action.href} className="text-muted-foreground hover:text-foreground group/a inline-flex items-center gap-1 text-xs font-medium transition-colors">
            {action.label}
            <ArrowRight className="size-3 transition-transform group-hover/a:translate-x-0.5" aria-hidden />
          </Link>
        ) : null}
      </header>
      <div className="flex-1 px-5 pb-5">{children}</div>
    </section>
  );
}

function Unavailable({ what }: { what: string }) {
  return <p className="text-muted-foreground py-6 text-center text-sm">{what} is unavailable right now.</p>;
}

const HEALTH_LABEL: Record<string, string> = {
  database: "Database",
  queue: "Job queue",
  worker: "Execution worker",
  scheduler: "Scheduler",
  runner: "Sandbox runner",
};

// ---------------------------------------------------------------------------------- page

export function WorkspaceOverview() {
  const { session, activeWorkspace } = useAuth();
  const [state, failed] = useWorkspaceState();
  const { datasets, pipelines, documents, overview, activity, history, alerts, health } = state;

  const pipelineMix = useMemo(() => {
    const m = { valid: 0, attention: 0 };
    for (const p of pipelines ?? []) {
      if (p.latest_status === "valid") m.valid++;
      else m.attention++;
    }
    return m;
  }, [pipelines]);

  // The hour comes from the browser after hydration; the prerender shows a neutral greeting.
  const hour = useSyncExternalStore(noopSubscribe, () => new Date().getHours(), () => null);
  const greeting = hour == null ? "Welcome back" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const name = session?.user.display_name?.split(" ")[0];
  const rows = datasets?.reduce((n, d) => n + (d.row_count ?? 0), 0) ?? null;
  const scheduleActive = overview?.schedules.active ?? 0;
  const scheduleBlocked = overview?.schedules.blocked ?? 0;
  const openAlerts = overview ? overview.alerts.open + overview.alerts.acknowledged : null;
  const critical = overview?.alerts.by_severity.critical ?? 0;

  return (
    <div className="space-y-5">
      {/* Hero */}
      <section className="animate-fade-up flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="eyebrow">{activeWorkspace?.name ?? "Workspace"} · overview</p>
          <h1 className="mt-1.5 text-[1.75rem] leading-tight font-semibold tracking-tight">
            {greeting}
            {name ? `, ${name}` : ""}
          </h1>
          <p className="text-muted-foreground mt-1 text-[14.5px]">
            The state of your data engineering workspace, from recorded data only.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link href="/datasets?upload=1" className="bg-card hover:bg-muted ring-foreground/10 shadow-control focus-visible:ring-ring/50 inline-flex h-9 items-center gap-2 rounded-lg px-3.5 text-sm font-medium ring-1 transition-colors outline-none focus-visible:ring-3">
            <Upload className="size-4" aria-hidden /> Upload dataset
          </Link>
          <Link href="/pipelines?new=1" className="brand-gradient shadow-raised focus-visible:ring-ring/50 inline-flex h-9 items-center gap-2 rounded-lg px-3.5 text-sm font-medium text-white transition-[filter] outline-none hover:brightness-110 focus-visible:ring-3">
            <Plus className="size-4" aria-hidden /> New pipeline plan
          </Link>
        </div>
      </section>

      {datasets && pipelines && overview ? (
        <GettingStarted datasets={datasets.length} pipelines={pipelines.length} runs={overview.total} />
      ) : null}

      {/* KPI strip */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Metric href="/datasets" icon={FileSpreadsheet} label="Datasets" value={datasets?.length ?? null} unavailable={failed.has("datasets")} sub={rows != null ? `${rows.toLocaleString()} profiled rows` : "Loading…"} delay={0} />
        <Metric href="/pipelines" icon={Workflow} label="Pipelines" value={pipelines?.length ?? null} unavailable={failed.has("pipelines")} sub={pipelines ? `${pipelineMix.valid} valid · ${pipelineMix.attention} need attention` : "Loading…"} delay={40} />
        <Metric href="/knowledge" icon={BookOpen} label="Documents" value={documents?.total ?? null} unavailable={failed.has("documents")} sub={documents ? `${documents.indexed} indexed for retrieval` : "Loading…"} delay={80} accent="bg-signal/12 text-signal" />
        <Metric href="/operations?tab=executions" icon={Activity} label="Runs · 30 days" value={overview?.total ?? null} unavailable={failed.has("overview")} sub={overview ? `${overview.queued + overview.running} queued or running` : "Loading…"} delay={120} accent="bg-signal/12 text-signal" />
        <Metric href="/operations?tab=schedules" icon={CalendarClock} label="Active schedules" value={overview ? scheduleActive : null} unavailable={failed.has("overview")} sub={overview ? (scheduleBlocked ? `${scheduleBlocked} blocked, needs attention` : "None blocked") : "Loading…"} delay={160} accent={scheduleBlocked ? "bg-warning/15 text-warning" : undefined} />
        <Metric href="/operations?tab=alerts" icon={CircleAlert} label="Open alerts" value={openAlerts} unavailable={failed.has("overview")} sub={overview ? (critical ? `${critical} critical` : "No critical alerts") : "Loading…"} delay={200} accent={critical ? "bg-destructive/12 text-destructive" : openAlerts ? "bg-warning/15 text-warning" : "bg-success/12 text-success"} />
      </div>

      {/* Charts row */}
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Panel title="Execution activity · last 30 days" action={{ label: "All executions", href: "/operations?tab=executions" }} delay={120}>
          {failed.has("activity") ? <Unavailable what="Execution activity" /> : activity ? <ActivityBars activity={activity} /> : <Skeleton className="h-40 w-full" />}
          {overview ? (
            <dl className="mt-4 grid grid-cols-3 gap-3 border-t pt-4 text-[13px]">
              <div>
                <dt className="text-muted-foreground text-xs">Median duration</dt>
                <dd className="mt-0.5 font-medium tabular-nums">{overview.duration_median_ms == null ? "Not measured" : ms(overview.duration_median_ms)}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground text-xs">Rows processed</dt>
                <dd className="mt-0.5 font-medium tabular-nums">{overview.input_rows == null ? "Not measured" : overview.input_rows.toLocaleString()}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground text-xs">Rejection rate</dt>
                <dd className="mt-0.5 font-medium tabular-nums">{overview.rejection_rate == null ? "Not measured" : pct(overview.rejection_rate)}</dd>
              </div>
            </dl>
          ) : null}
        </Panel>
        <Panel title="Run outcomes" action={{ label: "Operations", href: "/operations" }} delay={160}>
          {failed.has("overview") ? <Unavailable what="Run outcome data" /> : overview ? <OutcomeRing overview={overview} /> : <Skeleton className="h-36 w-full" />}
        </Panel>
      </div>

      {/* Activity row */}
      <div className="grid gap-4 lg:grid-cols-2 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,0.9fr)]">
        <Panel title="Recent executions" action={{ label: "View all", href: "/operations?tab=executions" }} delay={200}>
          {failed.has("history") ? (
            <Unavailable what="Execution history" />
          ) : history == null ? (
            <div className="space-y-3">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-9 w-full" />)}</div>
          ) : history.length === 0 ? (
            <p className="text-muted-foreground py-6 text-center text-sm">No executions yet. Runs appear here after approval.</p>
          ) : (
            <ol className="relative space-y-0.5 before:absolute before:top-2 before:bottom-2 before:left-[11px] before:w-px before:bg-border">
              {history.map((h) => (
                <li key={h.id}>
                  <Link
                    href={`/operations?tab=executions&execution=${h.id}`}
                    className="hover:bg-muted/60 focus-visible:ring-ring/50 relative flex items-center gap-3 rounded-lg py-2 pr-2 pl-0 transition-colors outline-none focus-visible:ring-2"
                  >
                    <span className="bg-card relative z-10 flex size-6 shrink-0 items-center justify-center rounded-full border">
                      <span
                        className={cn(
                          "size-2 rounded-full",
                          h.status === "succeeded"
                            ? "bg-success"
                            : h.status === "succeeded_with_warnings"
                              ? "bg-warning"
                              : h.status === "queued" || h.status === "running"
                                ? "bg-signal animate-pulse"
                                : h.status === "cancelled"
                                  ? "bg-muted-foreground"
                                  : "bg-destructive",
                        )}
                      />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-mono text-[13px] font-medium">
                        {h.pipeline_name ?? "Pipeline"} <span className="text-muted-foreground font-sans font-normal">v{h.version}</span>
                      </span>
                      <span className="text-muted-foreground block truncate text-xs">
                        {h.trigger === "scheduled" ? "Scheduled" : h.trigger === "retry" ? "Retry" : "Manual"} · {relative(h.created_at)}
                        {h.input_rows != null ? ` · ${h.input_rows.toLocaleString()} rows in` : ""}
                        {h.failure_code ? ` · ${failureLabel(h.failure_code)}` : ""}
                      </span>
                    </span>
                    <RunStatus status={h.status} />
                  </Link>
                </li>
              ))}
            </ol>
          )}
        </Panel>

        <Panel title="Attention" action={{ label: "Alerts", href: "/operations?tab=alerts" }} delay={240}>
          {failed.has("alerts") ? (
            <Unavailable what="Alert data" />
          ) : alerts == null ? (
            <div className="space-y-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-12 w-full" />)}</div>
          ) : alerts.length === 0 ? (
            <div className="flex flex-col items-center gap-2 py-8 text-center">
              <span className="bg-success/12 text-success flex size-10 items-center justify-center rounded-full">
                <CheckCircle2 className="size-5" aria-hidden />
              </span>
              <p className="text-sm font-medium">All clear</p>
              <p className="text-muted-foreground text-xs">No unresolved alerts in this workspace.</p>
            </div>
          ) : (
            <ul className="space-y-2">
              {alerts.map((a) => (
                <li key={a.id}>
                  <Link
                    href={`/operations?tab=alerts&alert=${a.id}`}
                    className={cn(
                      "hover:bg-muted/50 focus-visible:ring-ring/50 block rounded-lg border-l-[3px] border-y border-r p-3 transition-colors outline-none focus-visible:ring-2",
                      a.severity === "critical" ? "border-l-destructive" : a.severity === "warning" ? "border-l-warning" : "border-l-primary",
                    )}
                  >
                    <span className="flex items-center gap-2">
                      <SeverityBadge severity={a.severity} />
                      <span className="text-muted-foreground ml-auto text-[11px]">{relative(a.last_seen_at)}</span>
                    </span>
                    <span className="mt-1.5 block truncate text-sm font-medium">{a.title}</span>
                    <span className="text-muted-foreground block text-xs capitalize">{a.status}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Panel>

        <Panel title="Platform health" action={{ label: "Details", href: "/operations" }} className="lg:col-span-2 xl:col-span-1" delay={280}>
          {failed.has("health") ? (
            <Unavailable what="Health information" />
          ) : health == null ? (
            <div className="space-y-3">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-5 w-full" />)}</div>
          ) : (
            <ul className="space-y-1">
              {(["database", "queue", "worker", "scheduler", "runner"] as const).map((k) => {
                const c = health[k];
                return (
                  <li key={k} className="flex items-center gap-2.5 rounded-md py-1.5 text-[13px]">
                    <span
                      className={cn(
                        "size-2 rounded-full",
                        c.status === "ok" ? "bg-success text-success animate-pulse-ring" : c.status === "unavailable" ? "bg-destructive" : "bg-muted-foreground",
                      )}
                      aria-hidden
                    />
                    <span className="flex-1">{HEALTH_LABEL[k]}</span>
                    <span className={cn("text-xs font-medium", c.status === "ok" ? "text-success" : c.status === "unavailable" ? "text-destructive" : "text-muted-foreground")}>
                      {c.status === "ok" ? "Operational" : c.status === "unavailable" ? "Unavailable" : "Unknown"}
                    </span>
                  </li>
                );
              })}
              <li className="text-muted-foreground flex items-center gap-1.5 border-t pt-2.5 text-xs">
                <Clock3 className="size-3" aria-hidden /> Checked {relative(health.checked_at)}
                {health.workspace.stale_runs ? ` · ${health.workspace.stale_runs} stale run(s)` : ""}
              </li>
            </ul>
          )}
        </Panel>
      </div>

      {/* Recent resources */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Recent pipelines" action={{ label: "Pipeline Studio", href: "/pipelines" }} delay={300}>
          {pipelines == null ? (
            failed.has("pipelines") ? <Unavailable what="The pipeline list" /> : <Skeleton className="h-24 w-full" />
          ) : pipelines.length === 0 ? (
            <p className="text-muted-foreground py-6 text-center text-sm">No pipelines yet.</p>
          ) : (
            <ul className="divide-y">
              {pipelines.slice(0, 5).map((p) => (
                <li key={p.id}>
                  <Link href={`/pipelines?pipeline=${p.id}`} className="hover:bg-muted/50 -mx-2 flex items-center gap-3 rounded-md px-2 py-2.5 transition-colors">
                    <Workflow className="text-primary size-4 shrink-0" aria-hidden />
                    <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium">{p.name}</span>
                    <span className="text-muted-foreground text-xs">v{p.latest_version} · {relative(p.updated_at)}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <Panel title="Recent datasets" action={{ label: "Dataset explorer", href: "/datasets" }} delay={340}>
          {datasets == null ? (
            failed.has("datasets") ? <Unavailable what="The dataset list" /> : <Skeleton className="h-24 w-full" />
          ) : datasets.length === 0 ? (
            <p className="text-muted-foreground py-6 text-center text-sm">No datasets yet.</p>
          ) : (
            <ul className="divide-y">
              {datasets.slice(0, 5).map((d) => (
                <li key={d.id}>
                  <Link href={`/datasets?dataset=${d.id}`} className="hover:bg-muted/50 -mx-2 flex items-center gap-3 rounded-md px-2 py-2.5 transition-colors">
                    <Database className="text-signal size-4 shrink-0" aria-hidden />
                    <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium">{d.name}</span>
                    <span className="text-muted-foreground text-xs tabular-nums">
                      {d.row_count?.toLocaleString() ?? "—"} × {d.column_count ?? "—"} · {relative(d.created_at)}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </div>
  );
}
