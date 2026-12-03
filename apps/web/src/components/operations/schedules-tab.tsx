"use client";

import Link from "next/link";
import { Archive, Ban, Pause, Pencil, Play, PlayCircle } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError } from "@/lib/api/client";
import { listApprovals, type Approval } from "@/lib/api/executions";
import {
  attachApproval,
  getCandidates,
  getSchedule,
  listOccurrences,
  listSchedules,
  runScheduleNow,
  setScheduleState,
  updateSchedule,
  type Candidates,
  type Occurrence,
  type Schedule,
  type ScheduleState,
} from "@/lib/api/operations";
import { cn } from "@/lib/utils";

import { DASH, relative, shortId, when } from "./format";
import { ScheduleForm } from "./schedule-form";
import { Empty, ErrorNote, NativeSelect, OpsLink, RunStatus, Updated } from "./shared";
import { usePolling } from "./use-polling";

export const STATE_META: Record<ScheduleState, { label: string; tone: string }> = {
  active: { label: "Active", tone: "border-emerald-600/40 text-emerald-700 dark:text-emerald-400" },
  paused: { label: "Paused", tone: "border-muted-foreground/40 text-muted-foreground" },
  blocked: { label: "Blocked", tone: "border-destructive/50 text-destructive" },
  completed: { label: "Completed", tone: "border-muted-foreground/40 text-muted-foreground" },
  disabled: { label: "Disabled", tone: "border-muted-foreground/40 text-muted-foreground" },
  archived: { label: "Archived", tone: "border-muted-foreground/40 text-muted-foreground" },
};

const OCC_TONE: Record<Occurrence["status"], string> = {
  pending: "text-sky-700 dark:text-sky-400",
  submitted: "text-emerald-700 dark:text-emerald-400",
  skipped: "text-muted-foreground",
  missed: "text-amber-700 dark:text-amber-400",
  blocked: "text-destructive",
  failed: "text-destructive",
};

export function ScheduleState({ state }: { state: ScheduleState }) {
  return (
    <Badge variant="outline" className={cn("text-[11px] font-normal", STATE_META[state].tone)}>
      {STATE_META[state].label}
    </Badge>
  );
}

export function SchedulesTab({ initial }: { initial: { schedule?: string; pipeline_id?: string } }) {
  const [stateFilter, setStateFilter] = useState<"" | ScheduleState>("");
  const [selected, setSelected] = useState<string | null>(initial.schedule ?? null);
  const list = usePolling(
    (s) => listSchedules({ state: stateFilter || undefined, pipeline_id: initial.pipeline_id, limit: 100 }, s),
    [stateFilter, initial.pipeline_id],
    20_000,
  );

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <section className="min-w-0 space-y-3">
        <div className="flex items-end justify-between gap-3">
          <NativeSelect
            label="State"
            value={stateFilter}
            onChange={(v) => setStateFilter(v as "" | ScheduleState)}
            options={[
              { value: "", label: "All except archived" },
              ...Object.entries(STATE_META).map(([value, m]) => ({ value, label: m.label })),
            ]}
          />
          <Updated at={list.updatedAt} onRefresh={list.refresh} />
        </div>
        <ErrorNote message={list.error} />
        {list.data && list.data.total === 0 ? (
          <Empty>
            No schedules yet. Create one from an approved pipeline in the{" "}
            <Link href="/pipelines" className="underline">
              Pipeline Builder
            </Link>{" "}
            (Execution step, “Schedule runs”).
          </Empty>
        ) : (
          <div className="rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Schedule</TableHead>
                  <TableHead>State</TableHead>
                  <TableHead>Next run</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(list.data?.items ?? []).map((s) => (
                  <TableRow
                    key={s.id}
                    className={cn("cursor-pointer", s.id === selected && "bg-muted/60")}
                    onClick={() => setSelected(s.id)}
                    onKeyDown={(e) => (e.key === "Enter" ? setSelected(s.id) : null)}
                    tabIndex={0}
                    aria-selected={s.id === selected}
                  >
                    <TableCell className="max-w-[220px]">
                      <p className="truncate text-sm font-medium">{s.name}</p>
                      <p className="text-muted-foreground truncate text-[11px]">{s.description}</p>
                    </TableCell>
                    <TableCell>
                      <ScheduleState state={s.state} />
                    </TableCell>
                    <TableCell className="text-xs" title={when(s.next_run_at, s.timezone)}>
                      {s.state === "active" ? relative(s.next_run_at) : DASH}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
      <section className="min-w-0">
        {selected ? (
          <ScheduleDetail key={selected} id={selected} onChanged={list.refresh} />
        ) : (
          <Empty>Select a schedule to see its runs, approval and controls.</Empty>
        )}
      </section>
    </div>
  );
}

function ScheduleDetail({ id, onChanged }: { id: string; onChanged: () => void }) {
  const detail = usePolling<Schedule>((s) => getSchedule(id, s), [id], 15_000);
  const occ = usePolling((s) => listOccurrences(id, s, 25), [id], 15_000);
  const [candidates, setCandidates] = useState<Candidates | null>(null);
  const [approvals, setApprovals] = useState<Approval[] | null>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const s = detail.data;

  const pipelineKey = s ? `${s.pipeline_id}:${s.version}` : null;
  useEffect(() => {
    if (!s) return;
    const controller = new AbortController();
    getCandidates(s.id, controller.signal).then(setCandidates).catch(() => setCandidates(null));
    listApprovals(s.pipeline_id, s.version, controller.signal)
      .then(setApprovals)
      .catch(() => setApprovals(null));
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pipelineKey, s?.id, s?.approval_id]);

  const act = async (label: string, fn: () => Promise<unknown>, success: string) => {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(success);
      detail.refresh();
      occ.refresh();
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The action failed.");
    } finally {
      setBusy(null);
    }
  };

  if (!s) return detail.error ? <ErrorNote message={detail.error} /> : <p className="text-muted-foreground text-sm">Loading…</p>;

  const fresh = (approvals ?? []).filter((a) => a.state === "valid" && a.id !== s.approval_id && a.dataset_id === s.dataset_id);
  const open = s.state !== "archived";

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          {s.name} <ScheduleState state={s.state} />
        </CardTitle>
        <CardDescription>
          {s.description} ·{" "}
          <Link className="underline-offset-4 hover:underline" href={`/pipelines?pipeline=${s.pipeline_id}&version=${s.version}`}>
            {s.pipeline_name ?? "pipeline"} v{s.version}
          </Link>{" "}
          on {s.dataset_name ?? "a deleted dataset"} (fixed snapshot)
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5 text-sm">
        {s.state_reason && (s.state === "blocked" || s.state === "paused" || s.state === "disabled") ? (
          <div className={cn("rounded-md border p-3 text-xs", s.state === "blocked" ? "border-destructive/40" : "")}>
            <p className="font-medium">{s.state === "blocked" ? "Why this schedule is blocked" : "State"}</p>
            <p className="text-muted-foreground mt-1">{s.state_reason}</p>
            {s.state === "blocked" ? (
              <p className="text-muted-foreground mt-2">
                Nothing runs until a person approves the pipeline again, attaches that approval here and resumes the schedule.
              </p>
            ) : null}
          </div>
        ) : null}
        <ErrorNote message={error} />
        {notice ? <p className="rounded-md border px-3 py-2 text-xs">{notice}</p> : null}

        <dl className="grid grid-cols-2 gap-3 text-xs">
          <div>
            <dt className="text-muted-foreground">Next run</dt>
            <dd>{s.state === "active" ? when(s.next_run_at, s.timezone) : DASH}</dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Last run</dt>
            <dd className="flex items-center gap-1.5">
              {s.last_execution ? (
                <>
                  <RunStatus status={s.last_execution.status} />
                  <OpsLink tab="executions" params={{ execution: s.last_execution.id }}>
                    {relative(s.last_execution.created_at)}
                  </OpsLink>
                </>
              ) : (
                DASH
              )}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Approval</dt>
            <dd>
              {s.approval_revoked ? "Revoked" : s.approval_expires_at ? `Expires ${when(s.approval_expires_at)}` : DASH}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Time zone · after downtime</dt>
            <dd>
              {s.timezone} · {s.misfire_policy === "skip" ? "skip missed runs" : "run the latest missed once"}
            </dd>
          </div>
        </dl>

        {s.upcoming.length && s.state === "active" ? (
          <div className="text-xs">
            <p className="text-muted-foreground mb-1">Upcoming</p>
            <ol className="space-y-0.5 tabular-nums">
              {s.upcoming.slice(0, 5).map((o) => (
                <li key={o.at} className={cn(o.beyond_approval && "text-muted-foreground")}>
                  {when(o.at, s.timezone)}
                  {o.beyond_approval ? " · blocked unless re-approved first" : ""}
                </li>
              ))}
            </ol>
          </div>
        ) : null}

        {open ? (
          <div className="flex flex-wrap gap-2">
            {s.state === "active" ? (
              <Button size="sm" variant="outline" disabled={!!busy} onClick={() => act("pause", () => setScheduleState(s.id, "pause"), "Schedule paused.")}>
                <Pause className="size-3.5" aria-hidden /> Pause
              </Button>
            ) : null}
            {s.state === "paused" || s.state === "blocked" || s.state === "disabled" ? (
              <Button size="sm" disabled={!!busy} onClick={() => act("resume", () => setScheduleState(s.id, "resume"), "Schedule resumed.")}>
                <Play className="size-3.5" aria-hidden /> Resume
              </Button>
            ) : null}
            {s.state === "active" || s.state === "paused" ? (
              <Button
                size="sm"
                variant="outline"
                disabled={!!busy}
                onClick={() => act("run", () => runScheduleNow(s.id), "Run requested. It goes through the same approval checks as a scheduled run.")}
              >
                <PlayCircle className="size-3.5" aria-hidden /> Run now
              </Button>
            ) : null}
            <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => setEditing((v) => !v)}>
              <Pencil className="size-3.5" aria-hidden /> Edit timing
            </Button>
            {s.state !== "disabled" ? (
              <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => act("disable", () => setScheduleState(s.id, "disable"), "Schedule disabled.")}>
                <Ban className="size-3.5" aria-hidden /> Disable
              </Button>
            ) : null}
            <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => act("archive", () => setScheduleState(s.id, "archive"), "Schedule archived. Its history is kept.")}>
              <Archive className="size-3.5" aria-hidden /> Archive
            </Button>
          </div>
        ) : (
          <p className="text-muted-foreground text-xs">Archived schedules are read-only; their run history is kept.</p>
        )}

        {editing ? (
          <div className="rounded-md border p-3">
            <ScheduleForm
              initial={s}
              approvalId={s.approval_id}
              submitLabel="Save timing"
              onCancel={() => setEditing(false)}
              onSubmit={async (v) => {
                await updateSchedule(s.id, { name: v.name || undefined, misfire_policy: v.misfire_policy, timing: v.timing });
                setEditing(false);
                setNotice("Timing saved as a new revision.");
                detail.refresh();
                onChanged();
              }}
            />
          </div>
        ) : null}

        {open && (s.state === "blocked" || fresh.length > 0) ? (
          <section className="space-y-2 rounded-md border p-3 text-xs">
            <p className="font-medium">Re-authorize</p>
            {fresh.length === 0 ? (
              <p className="text-muted-foreground">
                No newer valid approval of this version for the same input.{" "}
                <Link className="underline" href={`/pipelines?pipeline=${s.pipeline_id}&version=${s.version}`}>
                  Approve it again in the Pipeline Builder
                </Link>
                , then attach it here.
              </p>
            ) : (
              <ul className="space-y-1.5">
                {fresh.map((a) => (
                  <li key={a.id} className="flex items-center justify-between gap-2">
                    <span>
                      Approval {shortId(a.id)} · expires {when(a.expires_at)}
                    </span>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={!!busy}
                      onClick={() =>
                        act("attach", () => attachApproval(s.id, a.id), "Approval attached. Resume the schedule when you are ready.")
                      }
                    >
                      Attach
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ) : null}

        {candidates && candidates.candidates.length > 0 ? (
          <section className="space-y-1.5 rounded-md border p-3 text-xs">
            <p className="font-medium">Newer data detected</p>
            <p className="text-muted-foreground">{candidates.note}</p>
            <ul className="space-y-1">
              {candidates.candidates.slice(0, 5).map((c) => (
                <li key={c.dataset_id} className="flex flex-wrap items-center gap-2">
                  <Link className="underline-offset-4 hover:underline" href={`/datasets?dataset=${c.dataset_id}`}>
                    {c.name}
                  </Link>
                  <span className="text-muted-foreground">{relative(c.created_at)}</span>
                  <Badge variant="outline" className="text-[10px] font-normal">
                    {c.compatible ? "Schema compatible" : "Needs its own approval"}
                  </Badge>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <section>
          <h3 className="mb-2 text-xs font-medium uppercase tracking-wide">Occurrences</h3>
          {occ.data && occ.data.items.length === 0 ? (
            <p className="text-muted-foreground text-xs">No occurrence has been due yet.</p>
          ) : (
            <ol className="space-y-1.5 text-xs">
              {(occ.data?.items ?? []).map((o) => (
                <li key={o.id} className="grid grid-cols-[9rem_5rem_1fr] items-start gap-2">
                  <span className="tabular-nums" title={o.scheduled_for}>
                    {when(o.scheduled_for, s.timezone)}
                  </span>
                  <span className={cn("capitalize", OCC_TONE[o.status])}>
                    {o.trigger === "manual" ? "manual · " : ""}
                    {o.status}
                  </span>
                  <span className="text-muted-foreground min-w-0">
                    {o.execution_id ? (
                      <span className="inline-flex items-center gap-1.5">
                        <RunStatus status={o.execution_status} />
                        <OpsLink tab="executions" params={{ execution: o.execution_id }}>
                          run {shortId(o.execution_id)}
                        </OpsLink>
                      </span>
                    ) : (
                      o.reason
                    )}
                  </span>
                </li>
              ))}
            </ol>
          )}
        </section>
      </CardContent>
    </Card>
  );
}
