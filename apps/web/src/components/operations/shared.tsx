"use client";

import Link from "next/link";
import { AlertTriangle, CheckCircle2, CircleDashed, Info, OctagonAlert, XCircle } from "lucide-react";
import type { ReactNode } from "react";

import { STATUS_LABELS } from "@/components/pipelines/execution-workspace";
import { Badge } from "@/components/ui/badge";
import type { ExecutionStatus } from "@/lib/api/executions";
import type { Severity } from "@/lib/api/operations";
import { cn } from "@/lib/utils";

export function RunStatus({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="text-muted-foreground">—</span>;
  const meta = STATUS_LABELS[status as ExecutionStatus];
  const label = meta?.label.replace(" (re-verifying)", "").replace(" in sandbox", "") ?? status;
  return (
    <Badge variant="outline" className={cn("text-[11px] font-normal", meta?.tone)}>
      {label}
    </Badge>
  );
}

const SEVERITY: Record<Severity, { label: string; tone: string; icon: ReactNode }> = {
  critical: {
    label: "Critical",
    tone: "border-destructive/50 text-destructive",
    icon: <OctagonAlert className="size-3" aria-hidden />,
  },
  warning: {
    label: "Warning",
    tone: "border-amber-600/40 text-amber-700 dark:text-amber-400",
    icon: <AlertTriangle className="size-3" aria-hidden />,
  },
  info: {
    label: "Info",
    tone: "border-sky-600/40 text-sky-700 dark:text-sky-400",
    icon: <Info className="size-3" aria-hidden />,
  },
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  const s = SEVERITY[severity];
  return (
    <Badge variant="outline" className={cn("gap-1 text-[11px] font-normal", s.tone)}>
      {s.icon}
      {s.label}
    </Badge>
  );
}

export function ComponentState({ status }: { status: string }) {
  if (status === "ok")
    return (
      <span className="inline-flex items-center gap-1 text-emerald-700 dark:text-emerald-400">
        <CheckCircle2 className="size-3.5" aria-hidden /> Available
      </span>
    );
  if (status === "unavailable")
    return (
      <span className="text-destructive inline-flex items-center gap-1">
        <XCircle className="size-3.5" aria-hidden /> Unavailable
      </span>
    );
  return (
    <span className="text-muted-foreground inline-flex items-center gap-1">
      <CircleDashed className="size-3.5" aria-hidden /> Unknown
    </span>
  );
}

export function opsHref(tab: string, params: Record<string, string | undefined> = {}): string {
  const q = new URLSearchParams({ tab });
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
  return `/operations?${q.toString()}`;
}

export function OpsLink({ tab, params, children, className }: { tab: string; params?: Record<string, string | undefined>; children: ReactNode; className?: string }) {
  return (
    <Link href={opsHref(tab, params)} className={cn("underline-offset-4 hover:underline", className)}>
      {children}
    </Link>
  );
}

export function ErrorNote({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="border-destructive/40 text-destructive rounded-md border px-3 py-2 text-sm">
      {message}
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-muted-foreground rounded-md border border-dashed px-4 py-8 text-center text-sm">{children}</p>;
}

export function Updated({ at, onRefresh }: { at: Date | null; onRefresh: () => void }) {
  return (
    <button type="button" onClick={onRefresh} className="text-muted-foreground hover:text-foreground text-xs" title="Refresh now">
      {at ? `Updated ${at.toLocaleTimeString()}` : "Loading…"} · Refresh
    </button>
  );
}

/** Native select styled like the shadcn input (keyboard and screen-reader behaviour for free). */
export function NativeSelect({
  label,
  value,
  onChange,
  options,
  className,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
  className?: string;
}) {
  return (
    <label className={cn("flex flex-col gap-1 text-xs", className)}>
      <span className="text-muted-foreground">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="border-input bg-background focus-visible:ring-ring/50 h-8 rounded-md border px-2 text-sm outline-none focus-visible:ring-3"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}
