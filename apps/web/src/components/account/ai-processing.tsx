"use client";

import { useEffect, useState } from "react";
import { Loader2, ShieldCheck, Sparkles } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/api/client";
import { type ExternalAIConsent, getAIConsent, setAIConsent } from "@/lib/api/usage";

/**
 * External AI processing (M8). Off by default when the model is operated by a third party; the
 * server enforces the choice on every request. Turning it off takes effect immediately.
 */
export function AIProcessingSection() {
  const [state, setState] = useState<ExternalAIConsent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    getAIConsent(controller.signal)
      .then(setState)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof ApiError ? err.message : "Could not load AI settings.");
      });
    return () => controller.abort();
  }, []);

  async function toggle(enabled: boolean) {
    setBusy(true);
    setError(null);
    try {
      setState(await setAIConsent(enabled));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not change AI processing.");
    } finally {
      setBusy(false);
    }
  }

  const provider = state?.provider_label ?? "the AI provider";
  return (
    <Card className="lg:col-span-2">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          AI processing
          {state ? (
            <Badge variant={state.enabled ? "default" : "secondary"}>{state.enabled ? "AI answers on" : "Retrieval only"}</Badge>
          ) : null}
        </CardTitle>
        <CardDescription>How this workspace uses the AI model for answers and planning.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {!state ? (
          error ? (
            <p role="alert" className="text-destructive">{error}</p>
          ) : (
            <Loader2 className="text-muted-foreground size-4 animate-spin" aria-label="Loading" />
          )
        ) : !state.llm_configured ? (
          <p className="text-muted-foreground">No AI model is configured on this deployment. Search and citations still work.</p>
        ) : !state.consent_available ? (
          <p className="text-muted-foreground flex items-start gap-2">
            <ShieldCheck className="text-success mt-0.5 size-4 shrink-0" aria-hidden />
            Document passages and policy notes are never sent to {provider} on this deployment. The assistant shows
            matching passages with citations, without an AI-written answer. Pipeline planning sends only your
            requirement and the column names, types and counts; dataset records are never sent.
          </p>
        ) : !state.external_provider ? (
          <p className="text-muted-foreground flex items-start gap-2">
            <ShieldCheck className="text-success mt-0.5 size-4 shrink-0" aria-hidden />
            The AI model runs inside this DataPilot deployment. Your documents are not sent to an outside provider.
          </p>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-lg border p-3">
                <p className="font-medium">When on</p>
                <p className="text-muted-foreground mt-1 text-[13px] leading-relaxed">
                  Your question and the few document passages that best match it are sent to {provider} to write a cited
                  answer. Pipeline planning can use your policy documents and notes the same way.
                </p>
              </div>
              <div className="rounded-lg border p-3">
                <p className="font-medium">Always</p>
                <p className="text-muted-foreground mt-1 text-[13px] leading-relaxed">
                  Dataset records and whole documents are never sent. Search embeddings are computed inside DataPilot.
                  Planning without policies sends only the requirement and column names and types.
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-muted-foreground text-xs">
                {state.enabled && state.consented_at
                  ? `Turned on ${new Date(state.consented_at).toLocaleString()}. Turning it off applies immediately.`
                  : "Off: the assistant shows matching passages with citations, without an AI-written answer."}
              </p>
              {state.can_change ? (
                <Button variant={state.enabled ? "outline" : "default"} size="sm" onClick={() => toggle(!state.enabled)} disabled={busy}>
                  {busy ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Sparkles className="size-4" aria-hidden />}
                  {state.enabled ? "Turn off AI answers" : `Turn on AI answers with ${provider}`}
                </Button>
              ) : (
                <p className="text-muted-foreground text-xs">Only workspace owners and admins can change this.</p>
              )}
            </div>
            {error ? <p role="alert" className="text-destructive text-xs">{error}</p> : null}
          </>
        )}
      </CardContent>
    </Card>
  );
}
