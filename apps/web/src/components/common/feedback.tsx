"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Check, CheckCircle2, Copy, Info, TriangleAlert, X } from "lucide-react";

import { cn } from "@/lib/utils";

// ---------------------------------------------------------------------------------- toasts

type Tone = "success" | "info" | "warning";
interface ToastItem {
  id: number;
  title: string;
  description?: string;
  tone: Tone;
}

let items: ToastItem[] = [];
let nextId = 1;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

/** Show a transient, non-blocking confirmation. Never used for errors that need action. */
export function toast(title: string, options: { description?: string; tone?: Tone } = {}) {
  const item: ToastItem = { id: nextId++, title, description: options.description, tone: options.tone ?? "success" };
  items = [...items, item].slice(-4);
  emit();
  window.setTimeout(() => dismiss(item.id), 4200);
}

function dismiss(id: number) {
  items = items.filter((t) => t.id !== id);
  emit();
}

const EMPTY: ToastItem[] = [];
function useToasts(): ToastItem[] {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => items,
    () => EMPTY,
  );
}

const TONE_ICON = { success: CheckCircle2, info: Info, warning: TriangleAlert };
const TONE_CLASS = { success: "text-success", info: "text-primary", warning: "text-warning" };

export function Toaster() {
  const list = useToasts();
  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed right-4 bottom-4 z-[60] flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2"
    >
      {list.map((t) => {
        const Icon = TONE_ICON[t.tone];
        return (
          <div
            key={t.id}
            role="status"
            className="glass shadow-overlay animate-fade-up pointer-events-auto flex items-start gap-3 rounded-xl border p-3.5"
          >
            <Icon className={cn("mt-0.5 size-4 shrink-0", TONE_CLASS[t.tone])} aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium">{t.title}</p>
              {t.description ? <p className="text-muted-foreground mt-0.5 text-[13px]">{t.description}</p> : null}
            </div>
            <button
              type="button"
              onClick={() => dismiss(t.id)}
              className="text-muted-foreground hover:text-foreground focus-visible:ring-ring/50 -m-1 rounded p-1 outline-none focus-visible:ring-2"
              aria-label="Dismiss notification"
            >
              <X className="size-3.5" aria-hidden />
            </button>
          </div>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------------------ copy button

export function CopyButton({
  value,
  label = "Copy",
  className,
  iconOnly = false,
}: {
  value: string;
  label?: string;
  className?: string;
  iconOnly?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1400);
        } catch {
          toast("Copy failed", { tone: "warning", description: "The browser blocked clipboard access." });
        }
      }}
      aria-label={iconOnly ? label : undefined}
      title={label}
      className={cn(
        "text-muted-foreground hover:text-foreground hover:bg-muted focus-visible:ring-ring/50 inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-xs font-medium transition-colors outline-none focus-visible:ring-2",
        className,
      )}
    >
      {copied ? (
        <Check className="text-success size-3.5 animate-scale-in" aria-hidden />
      ) : (
        <Copy className="size-3.5" aria-hidden />
      )}
      {iconOnly ? null : copied ? "Copied" : label}
    </button>
  );
}

// --------------------------------------------------------------------------- animated number

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Counts up to a measured value once it is known. The final text is always the exact formatted
 * value; only the transition is interpolated.
 */
export function AnimatedNumber({
  value,
  format = (n) => Math.round(n).toLocaleString(),
  duration = 700,
}: {
  value: number;
  format?: (n: number) => string;
  duration?: number;
}) {
  const [shown, setShown] = useState(0);
  const from = useRef(0);
  useEffect(() => {
    // Reduced motion: a zero-length animation lands on the value in the first frame.
    const length = prefersReducedMotion() ? 0 : duration;
    const start = performance.now();
    const origin = from.current;
    let frame = 0;
    const tick = (now: number) => {
      const t = length === 0 ? 1 : Math.min(1, (now - start) / length);
      const eased = 1 - Math.pow(1 - t, 4);
      setShown(origin + (value - origin) * eased);
      if (t < 1) frame = requestAnimationFrame(tick);
      else from.current = value;
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value, duration]);
  return <span className="tabular-nums">{format(shown === value ? value : shown)}</span>;
}

// ---------------------------------------------------------------------------------- skeleton

export function Skeleton({ className }: { className?: string }) {
  return <span aria-hidden className={cn("skeleton block h-4", className)} />;
}
