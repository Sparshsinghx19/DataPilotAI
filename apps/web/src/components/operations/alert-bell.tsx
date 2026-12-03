"use client";

import { Bell } from "lucide-react";
import Link from "next/link";

import { useAuth } from "@/components/auth/auth-provider";
import { getAlertCounts } from "@/lib/api/operations";
import { cn } from "@/lib/utils";

import { usePolling } from "./use-polling";

/** Open-alert count for the active workspace; polls only while the tab is visible. */
export function AlertBell({ className }: { className?: string }) {
  const { activeWorkspace } = useAuth();
  const counts = usePolling((s) => getAlertCounts(s), [activeWorkspace?.id], 60_000);
  const open = counts.data?.open ?? 0;
  const critical = counts.data?.by_severity.critical ?? 0;
  const label = open ? `${open} open alert${open === 1 ? "" : "s"}${critical ? `, ${critical} critical` : ""}` : "No open alerts";
  return (
    <Link
      href="/operations?tab=alerts"
      aria-label={label}
      title={label}
      className={cn(
        "hover:bg-sidebar-accent/60 focus-visible:ring-ring/50 relative inline-flex size-8 items-center justify-center rounded-md outline-none focus-visible:ring-3",
        className,
      )}
    >
      <Bell className="text-muted-foreground size-4" aria-hidden />
      {open > 0 ? (
        <span
          className={cn(
            "absolute -top-0.5 -right-0.5 min-w-4 rounded-full px-1 text-center text-[10px] leading-4 font-medium tabular-nums",
            critical ? "bg-destructive text-white" : "bg-amber-500 text-black",
          )}
          aria-hidden
        >
          {open > 99 ? "99+" : open}
        </span>
      ) : null}
    </Link>
  );
}
