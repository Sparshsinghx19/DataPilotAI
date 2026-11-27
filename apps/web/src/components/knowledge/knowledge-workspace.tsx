"use client";

import { useCallback, useState } from "react";
import { useSearchParams } from "next/navigation";

import { ChatPanel } from "@/components/knowledge/chat-panel";
import { CitationSheet } from "@/components/knowledge/citation-sheet";
import { ConversationList } from "@/components/knowledge/conversation-list";
import { DocumentList } from "@/components/knowledge/document-list";
import { DocumentUpload } from "@/components/knowledge/document-upload";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { KnowledgeOverview } from "@/components/knowledge/knowledge-overview";
import {
  useConversations,
  useDocuments,
  useKnowledgeStatus,
} from "@/components/knowledge/use-knowledge-data";
import type {
  Citation,
  ConversationResponse,
  DocumentResponse,
  KnowledgeStatusResponse,
} from "@/lib/api/knowledge-types";
import { cn } from "@/lib/utils";

type MobileView = "chat" | "documents" | "conversations";

const MOBILE_VIEWS: { value: MobileView; label: string }[] = [
  { value: "chat", label: "Chat" },
  { value: "documents", label: "Documents" },
  { value: "conversations", label: "Conversations" },
];

const CONVERSATION_PARAM = "conversation";

function askDisabledReason(status: KnowledgeStatusResponse | null): string | null {
  if (!status) return null;
  if (status.llm.status === "not_configured") {
    return "Answering is unavailable because no language model is configured. Set LLM_BASE_URL on the API.";
  }
  if (status.documents.indexed === 0) {
    return status.documents.total === 0
      ? "Upload a document and wait for it to be indexed before asking questions."
      : "Wait for at least one document to finish indexing before asking questions.";
  }
  return null;
}

/**
 * Client root of /knowledge. Reads `?conversation=<id>` via useSearchParams, so it must render
 * inside <Suspense> (Cache Components).
 */
export function KnowledgeWorkspace() {
  const searchParams = useSearchParams();
  const conversationId = searchParams.get(CONVERSATION_PARAM) || null;

  const docs = useDocuments();
  const statusSignature = docs.documents.map((d) => `${d.id}:${d.status}:${d.chunk_count}`).join("|");
  const knowledge = useKnowledgeStatus(statusSignature);
  const convs = useConversations();

  const [mobileView, setMobileView] = useState<MobileView>("chat");
  const [selectedDocIds, setSelectedDocIds] = useState<string[]>([]);
  const [highlightedDocId, setHighlightedDocId] = useState<string | null>(null);
  const [activeCitation, setActiveCitation] = useState<Citation | null>(null);

  const indexedIds = new Set(docs.documents.filter((d) => d.status === "indexed").map((d) => d.id));
  const scopedDocumentIds = selectedDocIds.filter((id) => indexedIds.has(id));

  const selectConversation = useCallback((id: string | null) => {
    const params = new URLSearchParams(window.location.search);
    if (id) params.set(CONVERSATION_PARAM, id);
    else params.delete(CONVERSATION_PARAM);
    const query = params.toString();
    window.history.pushState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  }, []);

  const { upsert: upsertDocument, reload: reloadDocuments, remove: removeDocument } = docs;
  const handleDocumentChanged = useCallback(
    (document: DocumentResponse) => {
      upsertDocument(document);
      reloadDocuments(); // restarts polling while the document is processed
    },
    [upsertDocument, reloadDocuments],
  );

  function showDocument(id: string) {
    setHighlightedDocId(id);
    setMobileView("documents");
    requestAnimationFrame(() => {
      document.getElementById(`document-${id}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  }

  const conversationTitle =
    convs.conversations.find((conversation) => conversation.id === conversationId)?.title ?? null;

  return (
    <div className="space-y-5">
      <KnowledgeOverview
        status={knowledge.status}
        statusError={knowledge.error}
        onRetryStatus={knowledge.reload}
        documents={docs.documents}
        documentsUnavailable={Boolean(docs.error) && docs.documents.length === 0}
      />

      <div
        role="group"
        aria-label="Panel"
        className="inline-flex rounded-lg border bg-muted/40 p-0.5 xl:hidden"
      >
        {MOBILE_VIEWS.map((view) => (
          <button
            key={view.value}
            type="button"
            aria-pressed={mobileView === view.value}
            onClick={() => setMobileView(view.value)}
            className={cn(
              "rounded-md px-3 py-1 text-xs font-medium text-muted-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
              mobileView === view.value && "bg-background text-foreground shadow-sm",
            )}
          >
            {view.label}
          </button>
        ))}
      </div>

      <div className="grid gap-5 xl:grid-cols-[15rem_minmax(0,1fr)_21rem]">
        <aside
          aria-label="Conversations"
          className={cn(mobileView === "conversations" ? "block" : "hidden", "xl:block")}
        >
          <ConversationList
            conversations={convs.conversations}
            loaded={convs.loaded}
            error={convs.error}
            onRetry={convs.reload}
            selectedId={conversationId}
            onSelect={(id) => {
              selectConversation(id);
              setMobileView("chat");
            }}
            onDeleted={(id) => {
              convs.remove(id);
              if (id === conversationId) selectConversation(null);
            }}
          />
        </aside>

        <div className={cn(mobileView === "chat" ? "block" : "hidden", "min-w-0 xl:block")}>
          <ChatPanel
            conversationId={conversationId}
            conversationTitle={conversationTitle}
            questionMaxChars={knowledge.status?.limits.question_max_chars ?? null}
            disabledReason={askDisabledReason(knowledge.status)}
            hasDocuments={!docs.loaded || Boolean(docs.error) || docs.total > 0 || docs.documents.length > 0}
            scopedDocumentIds={scopedDocumentIds}
            onClearScope={() => setSelectedDocIds([])}
            onConversationCreated={(conversation: ConversationResponse) => {
              convs.upsert(conversation);
              selectConversation(conversation.id);
            }}
            onConversationActivity={() => {
              convs.reload();
              knowledge.reload(); // first question loads the embedding model; refresh its status
            }}
            onLeaveConversation={() => selectConversation(null)}
            onShowDocuments={() => setMobileView("documents")}
            onOpenCitation={setActiveCitation}
          />
        </div>

        <aside
          aria-label="Documents"
          className={cn(mobileView === "documents" ? "block" : "hidden", "space-y-3 xl:block")}
        >
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="text-sm font-semibold">Documents</h2>
            {scopedDocumentIds.length > 0 ? (
              <span className="text-[11px] text-muted-foreground">
                {scopedDocumentIds.length} selected for questions
              </span>
            ) : (
              <span className="text-[11px] text-muted-foreground">
                Select indexed documents to limit questions
              </span>
            )}
          </div>
          <DocumentUpload
            limits={knowledge.status?.limits ?? null}
            documents={docs.documents}
            onUploaded={handleDocumentChanged}
            onShowDocument={showDocument}
          />
          {docs.error ? (
            <ErrorNotice error={docs.error} fallback="Documents could not be loaded." onRetry={docs.reload} />
          ) : null}
          {!docs.loaded ? (
            <p role="status" className="text-xs text-muted-foreground">
              Loading documents…
            </p>
          ) : docs.error && docs.documents.length === 0 ? null : (
            <DocumentList
              documents={docs.documents}
              total={docs.total}
              highlightedId={highlightedDocId}
              selectedIds={scopedDocumentIds}
              onSelectedIdsChange={setSelectedDocIds}
              onDocumentChanged={handleDocumentChanged}
              onDocumentDeleted={(id) => {
                removeDocument(id);
                reloadDocuments();
              }}
            />
          )}
        </aside>
      </div>

      <CitationSheet
        citation={activeCitation}
        onOpenChange={(open) => {
          if (!open) setActiveCitation(null);
        }}
      />
    </div>
  );
}

/** Static placeholder shown while the workspace waits for URL search params. */
export function KnowledgeWorkspaceFallback() {
  return (
    <div role="status" className="space-y-5">
      <span className="sr-only">Loading Knowledge Assistant…</span>
      <div className="h-[92px] animate-pulse rounded-lg border bg-muted/30 motion-reduce:animate-none" />
      <div className="h-[28rem] animate-pulse rounded-xl border bg-muted/30 motion-reduce:animate-none" />
    </div>
  );
}
