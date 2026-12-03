"use client";

import { CalendarPlus } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { Approval } from "@/lib/api/executions";
import { createSchedule, listSchedules } from "@/lib/api/operations";

import { relative, when } from "./format";
import { ScheduleForm } from "./schedule-form";
import { ScheduleState } from "./schedules-tab";
import { OpsLink } from "./shared";
import { usePolling } from "./use-polling";

/**
 * Schedules of one pipeline version, and creating one from the current valid approval. A schedule
 * runs only the approved snapshot; it is blocked when the approval stops being valid.
 */
export function SchedulePanel({ pipelineId, version, approval }: { pipelineId: string; version: number; approval: Approval | null }) {
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<string | null>(null);
  const list = usePolling((s) => listSchedules({ pipeline_id: pipelineId, limit: 50 }, s), [pipelineId, version], 30_000);
  const mine = (list.data?.items ?? []).filter((s) => s.version === version);
  const canCreate = approval?.state === "valid";

  return (
    <section className="space-y-2" aria-label="Schedules">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">4. Schedule runs (optional)</h3>
        {canCreate && !creating ? (
          <Button type="button" size="sm" variant="outline" onClick={() => setCreating(true)}>
            <CalendarPlus className="size-4" aria-hidden /> Schedule runs
          </Button>
        ) : null}
      </div>
      <p className="text-muted-foreground text-xs">
        A schedule repeats this approved run on the same input snapshot. It never extends the approval: when the approval expires,
        is revoked or the input changes, the schedule is blocked until someone approves again and resumes it.
      </p>
      {!canCreate && mine.length === 0 ? <p className="text-muted-foreground text-xs">Approve the configuration above to schedule it.</p> : null}
      {creating && approval ? (
        <div className="rounded-md border p-3">
          <ScheduleForm
            approvalId={approval.id}
            submitLabel="Create schedule"
            onCancel={() => setCreating(false)}
            onSubmit={async (v) => {
              const s = await createSchedule({ ...v.timing, approval_id: approval.id, name: v.name, misfire_policy: v.misfire_policy });
              setCreated(s.id);
              setCreating(false);
              list.refresh();
            }}
          />
        </div>
      ) : null}
      {mine.length ? (
        <ul className="space-y-1 text-xs">
          {mine.map((s) => (
            <li key={s.id} className="flex flex-wrap items-center gap-2">
              <ScheduleState state={s.state} />
              <OpsLink tab="schedules" params={{ schedule: s.id }} className="font-medium">
                {s.name}
              </OpsLink>
              <span className="text-muted-foreground">
                {s.description}
                {s.state === "active" && s.next_run_at ? ` · next ${relative(s.next_run_at)} (${when(s.next_run_at, s.timezone)})` : ""}
              </span>
              {s.id === created ? <span className="text-emerald-700 dark:text-emerald-400">Created</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
