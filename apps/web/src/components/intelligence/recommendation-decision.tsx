"use client";

import { ShieldAlert } from "lucide-react";

import { BasisBadge, Disclosure, RecommendationEvidence } from "@/components/intelligence/evidence";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import type { ClarificationQuestion } from "@/lib/api/pipelines";
import { cn } from "@/lib/utils";

export const UNDECIDED = "";

/**
 * One evidence-backed recommendation asked as a decision: accept, an alternative, keep as is,
 * or decide later (not applied). Consequential recommendations start undecided; nothing is
 * applied unless chosen. Free text is passed to the planner as a modification request.
 */
export function RecommendationDecision({
  question,
  value,
  custom,
  disabled,
  onChange,
  onCustom,
}: {
  question: ClarificationQuestion;
  value: string;
  custom: string;
  disabled: boolean;
  onChange: (value: string) => void;
  onCustom: (text: string) => void;
}) {
  const rec = question.recommendation;
  if (!rec) return null;
  const name = `decision-${question.id}`;
  const choices = [...question.options, { value: UNDECIDED, label: "Decide later (not applied)", description: null }];
  return (
    <fieldset className="bg-background space-y-2 rounded-md border p-3" disabled={disabled}>
      <legend className="sr-only">{rec.title}</legend>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="text-sm font-medium">{rec.title}</p>
        <div className="flex flex-wrap gap-1">
          <BasisBadge basis={rec.basis} confidence={rec.confidence} />
          {rec.requires_approval ? (
            <Badge variant="outline" className="gap-1 text-[11px] font-normal">
              <ShieldAlert className="size-3" aria-hidden />
              Needs your approval
            </Badge>
          ) : null}
        </div>
      </div>
      <p className="text-muted-foreground text-xs">{rec.discovered}</p>
      <p className="text-xs">
        <span className="font-medium">Why it matters: </span>
        {rec.why}
      </p>
      <Disclosure label="Inspect evidence">
        <RecommendationEvidence rec={rec} />
      </Disclosure>
      <div role="radiogroup" aria-label={rec.title} className="grid gap-1 sm:grid-cols-2">
        {choices.map((o) => (
          <label
            key={o.value || "undecided"}
            className={cn(
              "hover:bg-muted/50 flex cursor-pointer items-start gap-2 rounded border px-2 py-1.5 text-sm",
              value === o.value && "border-primary bg-primary/5",
            )}
          >
            <input
              type="radio"
              name={name}
              className="mt-1"
              checked={value === o.value}
              onChange={() => onChange(o.value)}
            />
            <span className="min-w-0">
              <span className="block">{o.label}</span>
              {o.description ? <span className="text-muted-foreground block text-xs">{o.description}</span> : null}
            </span>
          </label>
        ))}
      </div>
      <Textarea
        rows={1}
        maxLength={1000}
        value={custom}
        onChange={(e) => onCustom(e.target.value)}
        aria-label={`Modify: ${rec.title}`}
        placeholder="Optional: modify this recommendation in your own words"
      />
    </fieldset>
  );
}
