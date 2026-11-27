import { AlertCircle } from "lucide-react";

import { QuotaHint } from "@/components/account/quota-hint";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import { cn } from "@/lib/utils";

interface ErrorNoticeProps {
  error: unknown;
  /** Fallback when the error is not an ApiError. */
  fallback?: string;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
  children?: React.ReactNode;
}

export function errorMessage(error: unknown, fallback = "Something went wrong."): string {
  if (error instanceof ApiError) return error.message;
  if (typeof error === "string") return error;
  return fallback;
}

/** Inline error banner that surfaces the API's safe message and request id. */
export function ErrorNotice({
  error,
  fallback,
  onRetry,
  retryLabel = "Retry",
  className,
  children,
}: ErrorNoticeProps) {
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <div
      role="alert"
      className={cn(
        "flex items-start gap-2.5 rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-xs text-destructive",
        className,
      )}
    >
      <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="font-medium break-words">{errorMessage(error, fallback)}</p>
        <QuotaHint error={error} />
        {children}
        {requestId ? (
          <p className="font-mono text-[11px] text-muted-foreground break-all">
            Request ID: {requestId}
          </p>
        ) : null}
      </div>
      {onRetry ? (
        <Button variant="outline" size="xs" onClick={onRetry} className="shrink-0">
          {retryLabel}
        </Button>
      ) : null}
    </div>
  );
}
