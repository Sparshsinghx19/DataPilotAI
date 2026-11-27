import { AlertTriangle, CheckCircle2, CircleDashed, XCircle } from "lucide-react";

import { ErrorNotice } from "@/components/knowledge/error-notice";
import type {
  ComponentState,
  DocumentResponse,
  KnowledgeStatusResponse,
} from "@/lib/api/knowledge-types";
import { formatDate, formatNumber } from "@/lib/formatters";
import { cn } from "@/lib/utils";

interface KnowledgeOverviewProps {
  status: KnowledgeStatusResponse | null;
  statusError: unknown;
  onRetryStatus: () => void;
  documents: DocumentResponse[];
  /** The document list failed to load, so "no uploads" would be misleading. */
  documentsUnavailable?: boolean;
}

const STATE_LABEL: Record<ComponentState, string> = {
  ok: "Ready",
  not_loaded: "Not loaded yet",
  not_configured: "Not configured",
  unavailable: "Unavailable",
  error: "Error",
};

function StateIcon({ state }: { state: ComponentState }) {
  const className = "size-3.5 shrink-0";
  switch (state) {
    case "ok":
      return <CheckCircle2 className={cn(className, "text-emerald-600 dark:text-emerald-400")} aria-hidden />;
    case "not_loaded":
      return <CircleDashed className={cn(className, "text-muted-foreground")} aria-hidden />;
    case "not_configured":
      return <AlertTriangle className={cn(className, "text-amber-600 dark:text-amber-400")} aria-hidden />;
    default:
      return <XCircle className={cn(className, "text-destructive")} aria-hidden />;
  }
}

function Metric({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border bg-card px-3 py-2.5">
      <p className="text-[11px] font-medium text-muted-foreground">{label}</p>
      <p className="text-xl font-semibold tabular-nums">{value}</p>
      {hint ? <p className="text-[11px] text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

function HealthItem({
  label,
  state,
  detail,
}: {
  label: string;
  state: ComponentState;
  detail: React.ReactNode;
}) {
  return (
    <li className="flex min-w-0 items-start gap-2 rounded-lg border bg-card px-3 py-2.5 text-xs">
      <StateIcon state={state} />
      <div className="min-w-0">
        <p className="font-medium">
          {label} <span className="font-normal text-muted-foreground">· {STATE_LABEL[state]}</span>
        </p>
        <div className="text-muted-foreground break-words">{detail}</div>
      </div>
    </li>
  );
}

/** Index counts and component health, from GET /knowledge/status and the document list. */
export function KnowledgeOverview({
  status,
  statusError,
  onRetryStatus,
  documents,
  documentsUnavailable = false,
}: KnowledgeOverviewProps) {
  const recent = [...documents]
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .slice(0, 3);

  if (!status) {
    return statusError ? (
      <ErrorNotice
        error={statusError}
        fallback="Knowledge status could not be loaded."
        onRetry={onRetryStatus}
      />
    ) : (
      <div
        role="status"
        className="h-[92px] animate-pulse rounded-lg border bg-muted/30 motion-reduce:animate-none"
      >
        <span className="sr-only">Loading knowledge status…</span>
      </div>
    );
  }

  const { documents: counts, embedding, vector_store: vectorStore, llm } = status;

  return (
    <section aria-label="Knowledge base overview" className="space-y-3">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-[repeat(4,minmax(0,1fr))_minmax(0,1.6fr)]">
        <Metric label="Indexed documents" value={formatNumber(counts.indexed)} hint={`of ${formatNumber(counts.total)} uploaded`} />
        <Metric label="Processing" value={formatNumber(counts.processing)} />
        <Metric label="Failed" value={formatNumber(counts.failed)} />
        <Metric label="Indexed chunks" value={formatNumber(counts.chunks)} />
        <div className="col-span-2 rounded-lg border bg-card px-3 py-2.5 md:col-span-4 xl:col-span-1">
          <p className="text-[11px] font-medium text-muted-foreground">Recent uploads</p>
          {documentsUnavailable ? (
            <p className="mt-1 text-xs text-muted-foreground">Unavailable — documents could not be loaded.</p>
          ) : recent.length === 0 ? (
            <p className="mt-1 text-xs text-muted-foreground">No documents uploaded yet.</p>
          ) : (
            <ul className="mt-1 space-y-0.5 text-xs">
              {recent.map((document) => (
                <li key={document.id} className="flex justify-between gap-2">
                  <span className="truncate font-medium" title={document.name}>
                    {document.name}
                  </span>
                  <span className="shrink-0 text-muted-foreground">{formatDate(document.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      <ul className="grid gap-3 md:grid-cols-3" aria-label="Component health">
        <HealthItem
          label="Embedding model"
          state={embedding.status}
          detail={
            <>
              <span className="font-mono">{embedding.model}</span>
              {embedding.dimension !== null ? ` · ${embedding.dimension} dimensions` : null}
              {embedding.status === "not_loaded" ? (
                <span className="block">Loads on first use.</span>
              ) : null}
            </>
          }
        />
        <HealthItem
          label="Vector store"
          state={vectorStore.status}
          detail={
            <>
              <span className="font-mono">{vectorStore.collection}</span>
              {vectorStore.vector_count !== null
                ? ` · ${formatNumber(vectorStore.vector_count)} vectors`
                : null}
            </>
          }
        />
        <HealthItem
          label="Language model"
          state={llm.status}
          detail={
            llm.status === "not_configured" ? (
              <span>
                LLM not configured. Documents can be uploaded and indexed, but answering questions
                requires <code className="font-mono">LLM_BASE_URL</code> to be set on the API.
              </span>
            ) : (
              <>
                <span className="font-mono">{llm.model ?? "Unknown model"}</span>
                {llm.endpoint_host ? (
                  <span className="block font-mono">{llm.endpoint_host}</span>
                ) : null}
              </>
            )
          }
        />
      </ul>
    </section>
  );
}
