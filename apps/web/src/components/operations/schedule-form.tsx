"use client";

import { CalendarClock } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api/client";
import { previewSchedule, type Schedule, type ScheduleKind, type SchedulePreview, type Timing } from "@/lib/api/operations";
import { cn } from "@/lib/utils";

import { when } from "./format";
import { ErrorNote, NativeSelect } from "./shared";

const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
const WEEKDAY_LABEL: Record<string, string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
const KINDS: { value: ScheduleKind; label: string }[] = [
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "interval", label: "Every N minutes" },
  { value: "once", label: "Once" },
  { value: "cron", label: "Cron expression" },
];

function browserZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function zones(current: string): string[] {
  let all: string[] = [];
  try {
    all = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
  } catch {
    all = [];
  }
  return Array.from(new Set(["UTC", current, ...all]));
}

/** datetime-local value (wall time in the browser) → ISO instant. */
function localToIso(value: string): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

function isoToLocal(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export interface ScheduleFormValue {
  name: string;
  misfire_policy: "skip" | "run_latest";
  timing: Timing;
}

export function ScheduleForm({
  approvalId,
  initial,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  /** Shows which preview occurrences the approval covers. */
  approvalId?: string | null;
  initial?: Schedule;
  submitLabel: string;
  onSubmit: (value: ScheduleFormValue) => Promise<void>;
  onCancel?: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [kind, setKind] = useState<ScheduleKind>(initial?.kind ?? "daily");
  const [timezone, setTimezone] = useState(initial?.timezone ?? browserZone());
  const [time, setTime] = useState(initial?.time_of_day ?? "02:00");
  const [weekdays, setWeekdays] = useState<string[]>(initial?.weekdays.length ? initial.weekdays : ["mon"]);
  const [minutes, setMinutes] = useState(String(initial?.interval_seconds ? initial.interval_seconds / 60 : 60));
  const [cron, setCron] = useState(initial?.cron_expression && initial.kind === "cron" ? initial.cron_expression : "0 6 * * 1-5");
  const [startAt, setStartAt] = useState(isoToLocal(initial?.start_at));
  const [endAt, setEndAt] = useState(isoToLocal(initial?.end_at));
  const [misfire, setMisfire] = useState<"skip" | "run_latest">(initial?.misfire_policy ?? "skip");
  const [preview, setPreview] = useState<SchedulePreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const timing: Timing = useMemo(() => {
    const base: Timing = { kind, timezone, start_at: localToIso(startAt), end_at: kind === "once" ? null : localToIso(endAt) };
    if (kind === "daily") return { ...base, time_of_day: time };
    if (kind === "weekly") return { ...base, time_of_day: time, weekdays };
    if (kind === "interval") return { ...base, interval_seconds: Math.round(Number(minutes) * 60) };
    if (kind === "cron") return { ...base, cron_expression: cron.trim() };
    return base;
  }, [kind, timezone, time, weekdays, minutes, cron, startAt, endAt]);

  useEffect(() => {
    const controller = new AbortController();
    const t = window.setTimeout(() => {
      previewSchedule({ ...timing, approval_id: approvalId ?? undefined, count: 6 }, controller.signal)
        .then((p) => {
          setPreview(p);
          setPreviewError(null);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setPreview(null);
          setPreviewError(err instanceof ApiError ? err.message : "Could not preview this schedule.");
        });
    }, 350);
    return () => {
      controller.abort();
      window.clearTimeout(t);
    };
  }, [timing, approvalId]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit({ name: name.trim(), misfire_policy: misfire, timing });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The schedule could not be saved.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-4" aria-label="Schedule">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">Name (optional)</span>
          <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} className="h-8" placeholder="Nightly load" />
        </label>
        <NativeSelect label="Repeats" value={kind} onChange={(v) => setKind(v as ScheduleKind)} options={KINDS} />
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {kind === "daily" || kind === "weekly" ? (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">Time of day (in the schedule&apos;s time zone)</span>
            <Input type="time" value={time} onChange={(e) => setTime(e.target.value)} className="h-8" required />
          </label>
        ) : null}
        {kind === "interval" ? (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">Every (minutes)</span>
            <Input type="number" min={5} step={1} value={minutes} onChange={(e) => setMinutes(e.target.value)} className="h-8" required />
          </label>
        ) : null}
        {kind === "cron" ? (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">Cron (5 fields: minute hour day month weekday)</span>
            <Input value={cron} onChange={(e) => setCron(e.target.value)} className="h-8 font-mono" maxLength={120} required />
          </label>
        ) : null}
        <NativeSelect label="Time zone" value={timezone} onChange={setTimezone} options={zones(timezone).map((z) => ({ value: z, label: z }))} />
      </div>

      {kind === "weekly" ? (
        <fieldset className="text-xs">
          <legend className="text-muted-foreground mb-1">Days</legend>
          <div className="flex flex-wrap gap-1">
            {WEEKDAYS.map((d) => {
              const on = weekdays.includes(d);
              return (
                <Button
                  key={d}
                  type="button"
                  size="sm"
                  variant={on ? "default" : "outline"}
                  className="h-7 w-12"
                  aria-pressed={on}
                  onClick={() => setWeekdays(on ? weekdays.filter((x) => x !== d) : [...weekdays, d])}
                >
                  {WEEKDAY_LABEL[d]}
                </Button>
              );
            })}
          </div>
        </fieldset>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-3">
        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">{kind === "once" ? "Run at" : "Starts (optional)"}</span>
          <Input type="datetime-local" value={startAt} onChange={(e) => setStartAt(e.target.value)} className="h-8" required={kind === "once"} />
        </label>
        {kind !== "once" ? (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">Ends (optional)</span>
            <Input type="datetime-local" value={endAt} onChange={(e) => setEndAt(e.target.value)} className="h-8" />
          </label>
        ) : null}
        <NativeSelect
          label="After downtime"
          value={misfire}
          onChange={(v) => setMisfire(v as "skip" | "run_latest")}
          options={[
            { value: "skip", label: "Skip missed runs" },
            { value: "run_latest", label: "Run the latest missed once" },
          ]}
        />
      </div>
      <p className="text-muted-foreground text-[11px]">
        Times entered here use your browser&apos;s clock; recurring times follow the selected time zone, including daylight-saving
        changes. A run never overlaps a previous run of the same schedule: an occurrence that is due while one is still running is
        skipped and recorded.
      </p>

      <section aria-label="Upcoming runs" className="bg-muted/40 rounded-md border p-3 text-xs">
        <p className="mb-1 flex items-center gap-1.5 font-medium">
          <CalendarClock className="size-3.5" aria-hidden />
          {preview ? preview.description : "Upcoming runs"}
        </p>
        {previewError ? (
          <p className="text-destructive">{previewError}</p>
        ) : preview ? (
          <>
            <ol className="space-y-0.5">
              {preview.occurrences.map((o) => (
                <li key={o.at} className={cn("tabular-nums", o.beyond_approval && "text-muted-foreground line-through")}>
                  {when(o.at, preview.timezone)} <span className="text-muted-foreground">({preview.timezone})</span>
                  {o.beyond_approval ? <span className="ml-1 no-underline"> · after the approval expires</span> : null}
                </li>
              ))}
              {preview.occurrences.length === 0 ? <li className="text-muted-foreground">No future runs for this timing.</li> : null}
            </ol>
            {preview.approval_expires_at ? (
              <p className="text-muted-foreground mt-2">
                The approval expires {when(preview.approval_expires_at)}. Runs after that are blocked until someone approves again and
                resumes the schedule; approvals are never extended automatically.
              </p>
            ) : null}
          </>
        ) : (
          <p className="text-muted-foreground">Calculating…</p>
        )}
      </section>

      <ErrorNote message={error} />
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy || Boolean(previewError)}>
          {busy ? "Saving…" : submitLabel}
        </Button>
        {onCancel ? (
          <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
      </div>
    </form>
  );
}
