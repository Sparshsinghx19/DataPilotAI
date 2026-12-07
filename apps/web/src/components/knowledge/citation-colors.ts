/**
 * Colour classes used to tell cited documents apart within one answer. Colour is never the
 * only signal: markers also carry the source id and an aria-label naming the document.
 */
const CITATION_COLORS = [
  "border-primary/40 bg-primary/10 text-primary dark:text-primary",
  "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-300",
  "border-warning/40 bg-warning/10 text-warning-ink dark:text-warning-ink",
  "border-success/40 bg-success/10 text-success dark:text-success",
  "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300",
  "border-teal-500/40 bg-teal-500/10 text-teal-700 dark:text-teal-300",
] as const;

export function citationColorClass(colorIndex: number): string {
  return CITATION_COLORS[colorIndex % CITATION_COLORS.length];
}
