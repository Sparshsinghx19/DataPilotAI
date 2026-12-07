import { Binary, Calendar, Hash, Percent, Type, type LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";

const TYPES: Record<string, { icon: LucideIcon; label: string; className: string }> = {
  integer: { icon: Hash, label: "int", className: "text-primary bg-primary/10" },
  float: { icon: Percent, label: "float", className: "text-primary bg-primary/10" },
  number: { icon: Hash, label: "num", className: "text-primary bg-primary/10" },
  boolean: { icon: Binary, label: "bool", className: "text-[oklch(0.5_0.17_300)] bg-[oklch(0.6_0.15_300/0.12)] dark:text-[oklch(0.78_0.12_300)]" },
  datetime: { icon: Calendar, label: "datetime", className: "text-signal bg-signal/12" },
  date: { icon: Calendar, label: "date", className: "text-signal bg-signal/12" },
};

/** Compact inferred-type indicator used in table headers and schema lists. */
export function ColumnType({ type, showLabel = true, className }: { type: string | undefined; showLabel?: boolean; className?: string }) {
  const t = TYPES[(type ?? "").toLowerCase()] ?? { icon: Type, label: type || "text", className: "text-muted-foreground bg-muted" };
  const Icon = t.icon;
  return (
    <span
      title={`Inferred type: ${type ?? "unknown"}`}
      className={cn("inline-flex shrink-0 items-center gap-1 rounded px-1 py-px font-mono text-[10px] font-medium", t.className, className)}
    >
      <Icon className="size-2.5" aria-hidden />
      {showLabel ? t.label : <span className="sr-only">{t.label}</span>}
    </span>
  );
}
