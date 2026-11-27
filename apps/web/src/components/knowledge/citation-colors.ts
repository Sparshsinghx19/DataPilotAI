/**
 * Colour classes used to tell cited documents apart within one answer. Colour is never the
 * only signal: markers also carry the source id and an aria-label naming the document.
 */
const CITATION_COLORS = [
  "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-300",
  "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300",
  "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300",
  "border-teal-500/40 bg-teal-500/10 text-teal-700 dark:text-teal-300",
] as const;

export function citationColorClass(colorIndex: number): string {
  return CITATION_COLORS[colorIndex % CITATION_COLORS.length];
}
