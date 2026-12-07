"use client";

import { Check, CheckCheck, CheckCircle2, CircleAlert, Eye } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api/client";
import { acknowledgeAlert, listAlerts, resolveAlert, type Alert, type AlertStatus, type Severity } from "@/lib/api/operations";
import { cn } from "@/lib/utils";

import { relative, when } from "./format";
import { Empty, ErrorNote, NativeSelect, OpsLink, SeverityBadge, Updated } from "./shared";
import { usePolling } from "./use-polling";

const CATEGORY: Record<string, string> = {
  execution_failed: "Run failed",
  execution_timeout: "Run timed out",
  repeated_transient_failure: "Retries exhausted",
  schedule_blocked: "Schedule blocked",
  approval_revoked: "Approval revoked",
  approval_expired: "Approval expired",
  approval_expiring: "Approval expiring",
  input_unavailable: "Input unavailable",
  schema_incompatible: "Schema incompatible",
  schedule_skipped: "Runs skipped or missed",
  quality_threshold: "Quality rule",
  empty_output: "Empty output",
  empty_input: "Empty input",
  volume_change: "Volume change",
  worker_unavailable: "Worker unavailable",
};

const SEVERITY_RANK: Record<string, number> = { critical: 0, warning: 1, info: 2 };
const GROUPS = [
  { status: "open", label: "Open", hint: "Needs attention", icon: CircleAlert, tone: "text-destructive" },
  { status: "acknowledged", label: "Acknowledged", hint: "Seen; still unresolved", icon: Eye, tone: "text-warning" },
  { status: "resolved", label: "Resolved", hint: "Closed by you or by a later successful run", icon: CheckCircle2, tone: "text-success" },
] as const;

export function AlertsTab({ onCountsChanged }: { onCountsChanged?: () => void }) {
  const [status, setStatus] = useState<AlertStatus | "unresolved" | "">("unresolved");
  const [severity, setSeverity] = useState<"" | Severity>("");
  const [offset, setOffset] = useState(0);
  const alerts = usePolling(
    (s) => listAlerts({ status: status || undefined, severity: severity || undefined, offset, limit: 50 }, s),
    [status, severity, offset],
    20_000,
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <NativeSelect
          label="Status"
          value={status}
          onChange={(v) => {
            setStatus(v as AlertStatus | "unresolved" | "");
            setOffset(0);
          }}
          options={[
            { value: "unresolved", label: "Open and acknowledged" },
            { value: "open", label: "Open" },
            { value: "acknowledged", label: "Acknowledged" },
            { value: "resolved", label: "Resolved" },
            { value: "", label: "All" },
          ]}
        />
        <NativeSelect
          label="Severity"
          value={severity}
          onChange={(v) => {
            setSeverity(v as "" | Severity);
            setOffset(0);
          }}
          options={[
            { value: "", label: "Any severity" },
            { value: "critical", label: "Critical" },
            { value: "warning", label: "Warning" },
            { value: "info", label: "Info" },
          ]}
        />
        <span className="ml-auto">
          <Updated at={alerts.updatedAt} onRefresh={alerts.refresh} />
        </span>
      </div>
      <p className="text-muted-foreground text-xs">
        Alerts are shown here only (no email or chat notifications). Repeated occurrences of the same problem update one alert;
        alerts resolve themselves when the condition clears, for example when a later run succeeds.
      </p>
      <ErrorNote message={alerts.error} />
      {alerts.data && alerts.data.total === 0 ? (
        <Empty>{status === "unresolved" ? "No open alerts." : "No alerts match these filters."}</Empty>
      ) : (
        <div className="space-y-6">
          {GROUPS.map((g) => {
            const items = (alerts.data?.items ?? [])
              .filter((a) => a.status === g.status)
              .sort((x, y) => SEVERITY_RANK[x.severity] - SEVERITY_RANK[y.severity] || y.last_seen_at.localeCompare(x.last_seen_at));
            if (!items.length) return null;
            return (
              <section key={g.status} aria-label={`${g.label} alerts`}>
                <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold">
                  <g.icon className={cn("size-4", g.tone)} aria-hidden />
                  {g.label}
                  <span className="bg-muted text-muted-foreground rounded-full px-2 py-0.5 text-xs font-medium tabular-nums">{items.length}</span>
                  <span className="text-muted-foreground text-xs font-normal">{g.hint}</span>
                </h3>
                <ul className="space-y-3">
                  {items.map((a) => (
                    <AlertCard
                      key={a.id}
                      alert={a}
                      onChanged={() => {
                        alerts.refresh();
                        onCountsChanged?.();
                      }}
                    />
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
      )}
      {alerts.data && alerts.data.total > 50 ? (
        <div className="flex justify-end gap-2">
          <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>
            Previous
          </Button>
          <Button size="sm" variant="outline" disabled={offset + 50 >= alerts.data.total} onClick={() => setOffset(offset + 50)}>
            Next
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function AlertCard({ alert: a, onChanged }: { alert: Alert; onChanged: () => void }) {
  const [resolving, setResolving] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setResolving(false);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The action failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <li
      className={cn(
        "panel relative overflow-hidden p-4 pl-5",
        a.status === "resolved" && "opacity-75",
      )}
    >
      <span
        aria-hidden
        className={cn(
          "absolute inset-y-0 left-0 w-1",
          a.status === "resolved" ? "bg-muted-foreground/30" : a.severity === "critical" ? "bg-destructive" : a.severity === "warning" ? "bg-warning" : "bg-primary",
        )}
      />
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={a.severity} />
            <Badge variant="outline" className="text-[11px] font-normal">
              {CATEGORY[a.category] ?? a.category}
            </Badge>
            <span className="text-muted-foreground text-xs capitalize">{a.status}</span>
          </div>
          <p className="font-medium">{a.title}</p>
          <p className="text-muted-foreground text-sm">{a.message}</p>
        </div>
        <div className="text-muted-foreground text-right text-xs" title={`First seen ${when(a.first_seen_at)}`}>
          <p>Last seen {relative(a.last_seen_at)}</p>
          {a.occurrence_count > 1 ? <p>{a.occurrence_count} occurrences</p> : null}
        </div>
      </div>
      {a.remediation ? (
        <p className="bg-muted/50 mt-3 rounded-md px-3 py-2 text-xs">
          <span className="font-medium">What to do: </span>
          {a.remediation}
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap items-center gap-3 text-xs">
        {a.execution_id ? (
          <OpsLink tab="executions" params={{ execution: a.execution_id }}>
            View run
          </OpsLink>
        ) : null}
        {a.schedule_id ? (
          <OpsLink tab="schedules" params={{ schedule: a.schedule_id }}>
            View schedule
          </OpsLink>
        ) : null}
        {a.pipeline_id && !a.execution_id ? (
          <OpsLink tab="executions" params={{ pipeline_id: a.pipeline_id }}>
            Pipeline runs
          </OpsLink>
        ) : null}
        <span className="ml-auto flex gap-2">
          {a.status === "open" ? (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => acknowledgeAlert(a.id))}>
              <Check className="size-3.5" aria-hidden /> Acknowledge
            </Button>
          ) : null}
          {a.status !== "resolved" && !resolving ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => setResolving(true)}>
              <CheckCheck className="size-3.5" aria-hidden /> Resolve
            </Button>
          ) : null}
        </span>
      </div>
      {resolving ? (
        <form
          className="mt-3 flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void run(() => resolveAlert(a.id, reason.trim()));
          }}
        >
          <Input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="What was done (required)"
            minLength={3}
            maxLength={500}
            className="h-8 flex-1"
            aria-label="Resolution note"
            required
          />
          <Button size="sm" type="submit" disabled={busy || reason.trim().length < 3}>
            Resolve alert
          </Button>
          <Button size="sm" type="button" variant="ghost" onClick={() => setResolving(false)}>
            Cancel
          </Button>
        </form>
      ) : null}
      {a.status === "resolved" && a.resolution_reason ? (
        <p className="text-muted-foreground mt-2 text-xs">
          Resolved {relative(a.resolved_at)}: {a.resolution_reason}
        </p>
      ) : a.status === "acknowledged" ? (
        <p className="text-muted-foreground mt-2 text-xs">Acknowledged {relative(a.acknowledged_at)}.</p>
      ) : null}
      <ErrorNote message={error} />
    </li>
  );
}
