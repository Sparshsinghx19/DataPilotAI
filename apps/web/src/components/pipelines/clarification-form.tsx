"use client";

import { useMemo, useState } from "react";
import { CircleHelp, Loader2, Send } from "lucide-react";

import { RecommendationDecision, UNDECIDED } from "@/components/intelligence/recommendation-decision";
import { PlanningProgress, usePlanningTimer } from "@/components/pipelines/plan-form";
import { ValidationErrors } from "@/components/pipelines/source-inputs";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import type { IntelligenceTrace } from "@/lib/api/intelligence";
import {
  revisePipeline,
  type ClarificationAnswer,
  type ClarificationQuestion,
  type PlanResponse,
} from "@/lib/api/pipelines";
import { cn } from "@/lib/utils";

interface Draft {
  values: string[];
  custom: string;
}

function initial(question: ClarificationQuestion): Draft {
  return { values: question.kind === "text" ? [] : [...question.suggested], custom: "" };
}

/**
 * Answers a clarification_required version. Questions come from the planner (schema-aware,
 * with suggested answers), from the model (free text) or, since M4.1, from data intelligence
 * (evidence-backed recommendations to accept, modify, reject or leave undecided). Submitting
 * creates the next version; nothing is planned until the user answers.
 */
export function ClarificationForm({
  pipelineId,
  baseVersion,
  questions: allQuestions,
  usePolicies,
  editable,
  onAnswered,
  intelligence,
}: {
  pipelineId: string;
  baseVersion: number;
  questions: ClarificationQuestion[];
  usePolicies: boolean;
  editable: boolean;
  onAnswered: (result: PlanResponse) => void;
  intelligence?: IntelligenceTrace | null;
}) {
  const questions = useMemo(() => allQuestions.filter((q) => q.source !== "intelligence"), [allQuestions]);
  const recommended = useMemo(() => allQuestions.filter((q) => q.source === "intelligence"), [allQuestions]);
  const [drafts, setDrafts] = useState<Record<string, Draft>>(() =>
    Object.fromEntries(allQuestions.map((q) => [q.id, initial(q)])),
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const seconds = usePlanningTimer(submitting);

  const set = (id: string, patch: Partial<Draft>) =>
    setDrafts((prev) => ({ ...prev, [id]: { ...prev[id], ...patch } }));

  const incomplete = useMemo(
    () =>
      questions.filter((q) => {
        const d = drafts[q.id];
        if (q.id === "keep_columns") return d.values.length === 0;
        if (q.kind === "text") return !d.custom.trim();
        if (q.kind === "single") return d.values.length === 0 && !d.custom.trim();
        return false; // multi: choosing nothing is a valid answer ("none of these")
      }),
    [questions, drafts],
  );

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    const answers: ClarificationAnswer[] = allQuestions.map((q) => ({
      question_id: q.id,
      values: q.kind === "text" ? [] : drafts[q.id].values.filter((v) => v !== UNDECIDED),
      custom: drafts[q.id].custom.trim() || null,
    }));
    try {
      onAnswered(
        await revisePipeline(pipelineId, { base_version: baseVersion, answers, use_policies: usePolicies }),
      );
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form
      onSubmit={submit}
      aria-label="Clarification questions"
      className="space-y-4 rounded-lg border border-amber-500/30 bg-amber-500/5 p-4"
    >
      <div className="flex items-start gap-2">
        <CircleHelp className="mt-0.5 size-4 shrink-0 text-amber-600" aria-hidden />
        <div>
          <p className="text-sm font-medium">A few answers are needed before planning</p>
          <p className="text-muted-foreground text-xs">
            Nothing has been planned yet. Low-impact suggestions are preselected; nothing is dropped,
            filtered, imputed, retyped or enforced unless you choose it.
          </p>
        </div>
      </div>

      {questions.map((q, index) => {
        const d = drafts[q.id];
        const toggle = (value: string, checked: boolean) =>
          set(q.id, {
            values: q.kind === "single"
              ? (checked ? [value] : [])
              : checked
                ? [...d.values, value]
                : d.values.filter((v) => v !== value),
          });
        return (
          <fieldset key={q.id} className="space-y-2" disabled={!editable || submitting}>
            <legend className="text-sm font-medium">
              {index + 1}. {q.question}
            </legend>
            {q.reason ? <p className="text-muted-foreground text-xs">{q.reason}</p> : null}
            {q.kind !== "text" && q.options.length > 0 ? (
              <>
                {q.kind === "multi" && q.options.length > 6 ? (
                  <div className="flex flex-wrap gap-1 text-xs">
                    <Button type="button" size="sm" variant="outline" onClick={() => set(q.id, { values: q.options.map((o) => o.value) })}>
                      All
                    </Button>
                    <Button type="button" size="sm" variant="outline" onClick={() => set(q.id, { values: [...q.suggested] })}>
                      Suggested
                    </Button>
                    <Button type="button" size="sm" variant="outline" onClick={() => set(q.id, { values: [] })}>
                      None
                    </Button>
                    <span className="text-muted-foreground self-center pl-1">
                      {d.values.length} of {q.options.length} selected
                    </span>
                  </div>
                ) : null}
                <div
                  role={q.kind === "single" ? "radiogroup" : "group"}
                  aria-label={q.question}
                  className={cn(
                    "grid gap-1",
                    q.options.length > 6 && "max-h-64 overflow-auto rounded-md border bg-background p-2 sm:grid-cols-2",
                  )}
                >
                  {q.options.map((o) => {
                    const checked = d.values.includes(o.value);
                    return (
                      <label key={o.value} className="hover:bg-muted/50 flex cursor-pointer items-start gap-2 rounded px-1.5 py-1 text-sm">
                        <Checkbox
                          className="mt-0.5"
                          checked={checked}
                          onCheckedChange={(v) => toggle(o.value, v === true)}
                          aria-label={o.label}
                        />
                        <span className="min-w-0">
                          <span className={cn("block", q.id === "keep_columns" && "font-mono text-xs")}>
                            {o.label}
                            {q.suggested.includes(o.value) ? (
                              <span className="text-muted-foreground ml-1 text-[10px] uppercase">suggested</span>
                            ) : null}
                          </span>
                          {o.description ? (
                            <span className="text-muted-foreground block text-xs">{o.description}</span>
                          ) : null}
                        </span>
                      </label>
                    );
                  })}
                </div>
              </>
            ) : null}
            {q.kind === "text" || q.allow_custom ? (
              <Textarea
                rows={q.kind === "text" ? 3 : 2}
                maxLength={1000}
                value={d.custom}
                onChange={(e) => set(q.id, { custom: e.target.value })}
                aria-label={q.kind === "text" ? `Answer to question ${index + 1}` : `Other details for question ${index + 1}`}
                placeholder={q.kind === "text" ? "Your answer" : "Optional: anything else (e.g. an allowed range)"}
              />
            ) : null}
          </fieldset>
        );
      })}

      {recommended.length ? (
        <section aria-label="Recommendations from the data" className="space-y-2">
          <div>
            <p className="text-sm font-medium">Recommended from the data ({recommended.length})</p>
            <p className="text-muted-foreground text-xs">
              {intelligence?.evidence === "metadata_only"
                ? "Schema-only source: these are hypotheses from names and declared metadata; no records were inspected."
                : `Based on ${intelligence?.sampled ? "a sample of " : ""}${(intelligence?.rows_analyzed ?? 0).toLocaleString()} analysed rows${intelligence?.complete === false ? " (analysis incomplete)" : ""}. Undecided recommendations are not applied.`}
            </p>
          </div>
          {recommended.map((q) => (
            <RecommendationDecision
              key={q.id}
              question={q}
              value={drafts[q.id].values[0] ?? UNDECIDED}
              custom={drafts[q.id].custom}
              disabled={!editable || submitting}
              onChange={(v) => set(q.id, { values: v === UNDECIDED ? [] : [v] })}
              onCustom={(t) => set(q.id, { custom: t })}
            />
          ))}
          <NotAsked intelligence={intelligence} asked={new Set(recommended.map((q) => q.id))} />
          <DecisionSummary questions={recommended} drafts={drafts} />
        </section>
      ) : null}

      {submitting ? <PlanningProgress seconds={seconds} /> : null}
      {error ? <ValidationErrors error={error} fallback="Could not submit the answers." /> : null}
      {editable ? (
        <div className="flex items-center justify-end gap-3">
          {incomplete.length ? (
            <span className="text-muted-foreground text-xs">Answer question {questions.indexOf(incomplete[0]) + 1} to continue.</span>
          ) : null}
          <Button type="submit" disabled={submitting || incomplete.length > 0}>
            {submitting ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Send className="size-4" aria-hidden />}
            Continue planning
          </Button>
        </div>
      ) : (
        <p className="text-muted-foreground text-xs">A newer version exists; these questions were answered there.</p>
      )}
    </form>
  );
}

function NotAsked({ intelligence, asked }: { intelligence?: IntelligenceTrace | null; asked: Set<string> }) {
  const unsupported = (intelligence?.recommendations ?? []).filter((r) => !r.supported);
  const advisories = (intelligence?.recommendations ?? []).filter(
    (r) => r.supported && r.kind === "advisory" && !asked.has(r.id),
  );
  if (!unsupported.length && !advisories.length) return null;
  return (
    <div className="text-muted-foreground space-y-1 text-xs">
      {unsupported.length ? (
        <div>
          <p className="text-foreground font-medium">Not supported by the pipeline operations (not applied):</p>
          <ul className="list-disc pl-4">
            {unsupported.map((r) => (
              <li key={r.id}>
                {r.title}
                {r.unsupported_reason ? ` — ${r.unsupported_reason}` : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {advisories.length ? (
        <div>
          <p className="text-foreground font-medium">Observations (informational, nothing changes):</p>
          <ul className="list-disc pl-4">
            {advisories.map((r) => (
              <li key={r.id}>{r.title}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function DecisionSummary({
  questions,
  drafts,
}: {
  questions: ClarificationQuestion[];
  drafts: Record<string, Draft>;
}) {
  const accepted = questions.flatMap((q) => {
    const value = drafts[q.id]?.values[0];
    const option = q.options.find((o) => o.value === value);
    return option && value !== "reject" ? [{ q, option }] : [];
  });
  const rejected = questions.filter((q) => drafts[q.id]?.values[0] === "reject").length;
  const undecided = questions.length - accepted.length - rejected;
  const removed = accepted.flatMap(({ option }) => option.effect?.drop_columns ?? []);
  return (
    <div className="bg-background rounded-md border p-3 text-xs" aria-live="polite">
      <p className="text-sm font-medium">Approved transformations before planning</p>
      {accepted.length ? (
        <ul className="mt-1 list-disc pl-4">
          {accepted.map(({ q, option }) => (
            <li key={q.id}>{option.label}</li>
          ))}
        </ul>
      ) : (
        <p className="text-muted-foreground mt-1">None yet.</p>
      )}
      {removed.length ? (
        <p className="mt-1 text-amber-700 dark:text-amber-400">Columns removed from the output: {removed.join(", ")}</p>
      ) : null}
      <p className="text-muted-foreground mt-1">
        {rejected} kept as is · {undecided} undecided (not applied)
      </p>
    </div>
  );
}
