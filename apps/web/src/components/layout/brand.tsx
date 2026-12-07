import { cn } from "@/lib/utils";

/** Product mark: two converging paths into one node (many sources, one governed pipeline). */
export function BrandMark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "brand-gradient relative flex size-8 shrink-0 items-center justify-center rounded-[10px] text-white shadow-raised",
        "shadow-[inset_0_1px_0_oklch(1_0_0/0.25)]",
        className,
      )}
      aria-hidden
    >
      <svg viewBox="0 0 24 24" className="size-[18px]" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d="M4 6c5 0 6 6 11 6" />
        <path d="M4 18c5 0 6-6 11-6" />
        <circle cx="18.5" cy="12" r="2.6" fill="currentColor" stroke="none" />
      </svg>
    </span>
  );
}
