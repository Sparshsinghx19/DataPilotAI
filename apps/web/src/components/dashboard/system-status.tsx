"use client";

import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/api/client";
import { getReadiness } from "@/lib/api/health";
import type { DependencyStatus, ReadinessResponse } from "@/lib/api/types";
import { publicConfig } from "@/lib/config";
import { cn } from "@/lib/utils";

type StatusState =
  | { kind: "loading" }
  | { kind: "loaded"; data: ReadinessResponse; checkedAt: Date }
  | { kind: "failed"; error: ApiError; checkedAt: Date };

type Tone = "ok" | "error" | "pending";

const DEPENDENCY_LABELS: Record<string, string> = {
  database: "PostgreSQL",
  redis: "Redis",
};

function StatusDot({ tone }: { tone: Tone }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-block size-2 shrink-0 rounded-full",
        tone === "ok" && "bg-success",
        tone === "error" && "bg-red-500",
        tone === "pending" && "bg-warning",
      )}
    />
  );
}

function StatusRow({ label, tone, value }: { label: string; tone: Tone; value: string }) {
  return (
    <div className="flex items-center justify-between gap-4 py-2.5">
      <span className="text-sm">{label}</span>
      <span className="text-muted-foreground flex items-center gap-2 text-sm tabular-nums">
        <StatusDot tone={tone} />
        {value}
      </span>
    </div>
  );
}

function describeDependency(status: DependencyStatus): { tone: Tone; value: string } {
  if (status.status === "ok") {
    return { tone: "ok", value: `Healthy · ${Math.round(status.latency_ms)} ms` };
  }
  return { tone: "error", value: status.error === "timeout" ? "Timed out" : "Unavailable" };
}

export function SystemStatus({ className }: { className?: string }) {
  const [state, setState] = useState<StatusState>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    getReadiness(controller.signal).then(
      (data) => setState({ kind: "loaded", data, checkedAt: new Date() }),
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const apiError =
          error instanceof ApiError ? error : new ApiError("Unexpected error.", "unknown_error", null);
        setState({ kind: "failed", error: apiError, checkedAt: new Date() });
      },
    );
    return () => controller.abort();
  }, [attempt]);

  const recheck = () => {
    setState({ kind: "loading" });
    setAttempt((value) => value + 1);
  };

  const apiRow: { tone: Tone; value: string } =
    state.kind === "loading"
      ? { tone: "pending", value: "Checking…" }
      : state.kind === "failed"
        ? { tone: "error", value: state.error.code === "timeout" ? "Timed out" : "Unreachable" }
        : { tone: "ok", value: "Reachable" };

  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>System status</CardTitle>
        <CardDescription>Live readiness of the API and its dependencies.</CardDescription>
      </CardHeader>
      <CardContent>
        <div className="divide-y" aria-live="polite">
          <StatusRow label="API" {...apiRow} />
          {Object.entries(DEPENDENCY_LABELS).map(([key, label]) => {
            const dependency = state.kind === "loaded" ? state.data.checks[key] : undefined;
            const row = dependency
              ? describeDependency(dependency)
              : { tone: "pending" as const, value: state.kind === "loading" ? "Checking…" : "Unknown" };
            return <StatusRow key={key} label={label} {...row} />;
          })}
        </div>
        {state.kind === "failed" ? (
          <p className="text-muted-foreground mt-3 text-xs">
            {state.error.message}
            {state.error.code === "api_unavailable" ? null : (
              <>
                {" "}Expected at <code className="font-mono">{publicConfig.apiBaseUrl || "this site (/api/v1)"}</code>.
              </>
            )}
          </p>
        ) : null}
        <div className="mt-4 flex items-center justify-between gap-3">
          <p className="text-muted-foreground text-xs">
            {state.kind === "loading" ? "Checking…" : `Last checked ${state.checkedAt.toLocaleTimeString()}`}
          </p>
          <Button variant="outline" size="sm" onClick={recheck} disabled={state.kind === "loading"}>
            <RefreshCw className={cn(state.kind === "loading" && "animate-spin")} aria-hidden />
            Check again
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
