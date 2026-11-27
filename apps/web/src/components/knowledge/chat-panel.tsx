"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Bot, FileUp, Loader2, MessageSquare, SendHorizontal, X } from "lucide-react";

import { AssistantAnswer } from "@/components/knowledge/assistant-answer";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api/client";
import { createConversation, listMessages, queryKnowledge } from "@/lib/api/knowledge";
import type {
  Citation,
  ConversationResponse,
  KnowledgeAnswerResponse,
  MessageResponse,
} from "@/lib/api/knowledge-types";
import { formatDate } from "@/lib/formatters";

const MESSAGE_PAGE_SIZE = 100;
const DEFAULT_QUESTION_MAX_CHARS = 2_000;

interface ChatPanelProps {
  conversationId: string | null;
  conversationTitle: string | null;
  questionMaxChars: number | null;
  /** Why asking is currently impossible (e.g. no LLM configured); null when it is possible. */
  disabledReason: string | null;
  hasDocuments: boolean;
  scopedDocumentIds: string[];
  onClearScope: () => void;
  onConversationCreated: (conversation: ConversationResponse) => void;
  onConversationActivity: () => void;
  onLeaveConversation: () => void;
  onShowDocuments: () => void;
  onOpenCitation: (citation: Citation) => void;
}

interface PendingQuestion {
  conversationId: string | null;
  question: string;
}

interface SendError {
  conversationId: string | null;
  question: string;
  error: unknown;
}

type AnswerMeta = Pick<
  KnowledgeAnswerResponse,
  "assistant_message_id" | "unknown_citations_removed" | "model" | "timings"
>;

export function ChatPanel({
  conversationId,
  conversationTitle,
  questionMaxChars,
  disabledReason,
  hasDocuments,
  scopedDocumentIds,
  onClearScope,
  onConversationCreated,
  onConversationActivity,
  onLeaveConversation,
  onShowDocuments,
  onOpenCitation,
}: ChatPanelProps) {
  const [threads, setThreads] = useState<Record<string, MessageResponse[]>>({});
  const [loadErrors, setLoadErrors] = useState<Record<string, unknown>>({});
  const [reloadKey, setReloadKey] = useState(0);
  const [pending, setPending] = useState<PendingQuestion | null>(null);
  const [sendError, setSendError] = useState<SendError | null>(null);
  const [answerMeta, setAnswerMeta] = useState<AnswerMeta | null>(null);
  const [draft, setDraft] = useState("");
  const loadSeq = useRef<Record<string, number>>({});
  const scrollRef = useRef<HTMLDivElement>(null);

  const maxChars = questionMaxChars ?? DEFAULT_QUESTION_MAX_CHARS;

  /** Fetches a conversation's messages; only the newest request per conversation is applied. */
  const fetchMessages = useCallback(async (id: string, signal?: AbortSignal) => {
    const seq = (loadSeq.current[id] ?? 0) + 1;
    loadSeq.current[id] = seq;
    try {
      const response = await listMessages(id, { limit: MESSAGE_PAGE_SIZE }, signal);
      if (signal?.aborted || loadSeq.current[id] !== seq) return;
      setThreads((previous) => ({ ...previous, [id]: response.items }));
      setLoadErrors((previous) => {
        const next = { ...previous };
        delete next[id];
        return next;
      });
    } catch (error) {
      if (signal?.aborted || loadSeq.current[id] !== seq) return;
      setLoadErrors((previous) => ({ ...previous, [id]: error }));
    }
  }, []);

  useEffect(() => {
    if (!conversationId) return;
    const controller = new AbortController();
    void fetchMessages(conversationId, controller.signal);
    return () => controller.abort();
  }, [conversationId, reloadKey, fetchMessages]);

  const messages = conversationId ? threads[conversationId] : undefined;
  const loadError = conversationId ? loadErrors[conversationId] : undefined;
  const loadingMessages = conversationId !== null && messages === undefined && loadError === undefined;
  const sending = pending !== null;
  const visiblePending = pending && pending.conversationId === conversationId ? pending : null;
  const visibleError = sendError && sendError.conversationId === conversationId ? sendError : null;

  useEffect(() => {
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages?.length, visiblePending, visibleError, conversationId]);

  async function ask(question: string, targetConversationId: string | null) {
    const trimmed = question.trim();
    if (!trimmed || sending) return;
    let activeId = targetConversationId;
    setSendError(null);
    setPending({ conversationId: activeId, question: trimmed });
    try {
      if (!activeId) {
        const conversation = await createConversation();
        activeId = conversation.id;
        setThreads((previous) => ({ ...previous, [conversation.id]: [] }));
        setPending({ conversationId: activeId, question: trimmed });
        onConversationCreated(conversation);
      }
      const answer = await queryKnowledge({
        question: trimmed,
        conversation_id: activeId,
        document_ids: scopedDocumentIds.length > 0 ? scopedDocumentIds : undefined,
      });
      setAnswerMeta({
        assistant_message_id: answer.assistant_message_id,
        unknown_citations_removed: answer.unknown_citations_removed,
        model: answer.model,
        timings: answer.timings,
      });
      await fetchMessages(activeId);
    } catch (error) {
      setSendError({ conversationId: activeId, question: trimmed, error });
      // The user message is persisted even when answering fails; show it.
      if (activeId) await fetchMessages(activeId);
    } finally {
      setPending(null);
      onConversationActivity();
    }
  }

  function submit() {
    if (disabledReason || sending) return;
    const question = draft.trim();
    if (!question || question.length > maxChars) return;
    setDraft("");
    void ask(question, conversationId);
  }

  const conversationMissing =
    loadError instanceof ApiError && loadError.code === "conversation_not_found";
  const showEmptyState = !loadingMessages && !loadError && (messages?.length ?? 0) === 0 && !visiblePending;
  const overLimit = draft.length > maxChars;

  return (
    <section aria-label="Chat" className="flex h-[70svh] min-h-[28rem] flex-col rounded-xl border bg-card xl:h-[calc(100svh-17rem)]">
      <header className="flex min-h-12 items-center gap-2 border-b px-4 py-2">
        <MessageSquare className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <h2 className="truncate text-sm font-semibold">
          {conversationId ? (conversationTitle ?? "Conversation") : "New conversation"}
        </h2>
      </header>

      <div
        ref={scrollRef}
        role="log"
        aria-live="polite"
        aria-relevant="additions"
        aria-busy={loadingMessages || sending}
        className="flex-1 space-y-4 overflow-y-auto px-4 py-4"
      >
        {loadingMessages ? (
          <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="size-3.5 animate-spin motion-reduce:animate-none" aria-hidden />
            Loading messages…
          </p>
        ) : null}

        {loadError ? (
          <ErrorNotice
            error={loadError}
            fallback="Messages could not be loaded."
            onRetry={conversationMissing ? onLeaveConversation : () => setReloadKey((key) => key + 1)}
            retryLabel={conversationMissing ? "Start a new conversation" : "Retry"}
          />
        ) : null}

        {showEmptyState ? (
          hasDocuments ? (
            <div className="mx-auto max-w-md py-8 text-center text-sm text-muted-foreground">
              <Bot className="mx-auto mb-2 size-6" aria-hidden />
              <p className="font-medium text-foreground">Ask a question about your documents</p>
              <p className="mt-1 text-xs">
                Answers are generated only from indexed documents and cite the passages they use.
                For example: “What is our naming convention for staging tables?” or “Which steps
                does the incident runbook list for a failed load?”
              </p>
            </div>
          ) : (
            <div className="mx-auto max-w-md py-8 text-center text-sm text-muted-foreground">
              <FileUp className="mx-auto mb-2 size-6" aria-hidden />
              <p className="font-medium text-foreground">Upload documents to get started</p>
              <p className="mt-1 text-xs">
                Add PDF, Markdown, or text documentation. Once indexed, you can ask questions and
                get answers with citations.
              </p>
              <Button size="sm" variant="outline" className="mt-3" onClick={onShowDocuments}>
                Go to documents
              </Button>
            </div>
          )
        ) : null}

        {messages?.map((message) =>
          message.role === "user" ? (
            <div key={message.id} className="flex justify-end">
              <div className="max-w-[85%] rounded-xl bg-primary px-3.5 py-2 text-sm text-primary-foreground">
                <span className="sr-only">You asked: </span>
                <p className="break-words whitespace-pre-wrap">{message.content}</p>
              </div>
            </div>
          ) : (
            <div key={message.id} className="flex gap-2.5">
              <div className="mt-1 flex size-6 shrink-0 items-center justify-center rounded-md bg-muted">
                <Bot className="size-3.5 text-muted-foreground" aria-hidden />
              </div>
              <div className="min-w-0 flex-1 space-y-1">
                <span className="sr-only">Assistant answered: </span>
                <AssistantAnswer
                  content={message.content}
                  status={message.status}
                  citations={message.citations}
                  onOpenCitation={onOpenCitation}
                />
                <p className="text-[11px] text-muted-foreground">
                  {formatDate(message.created_at)}
                  {answerMeta?.assistant_message_id === message.id ? (
                    <>
                      {answerMeta.model ? ` · ${answerMeta.model}` : ""}
                      {` · retrieval ${Math.round(answerMeta.timings.retrieval_ms)} ms · generation ${Math.round(answerMeta.timings.generation_ms)} ms`}
                      {answerMeta.unknown_citations_removed > 0
                        ? ` · ${answerMeta.unknown_citations_removed} unsupported citation marker(s) removed`
                        : ""}
                    </>
                  ) : null}
                </p>
              </div>
            </div>
          ),
        )}

        {visiblePending ? (
          <>
            <div className="flex justify-end">
              <div className="max-w-[85%] rounded-xl bg-primary/80 px-3.5 py-2 text-sm text-primary-foreground">
                <span className="sr-only">You asked: </span>
                <p className="break-words whitespace-pre-wrap">{visiblePending.question}</p>
              </div>
            </div>
            <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin motion-reduce:animate-none" aria-hidden />
              Searching documents and generating an answer. A local model can take up to a couple of
              minutes.
            </p>
          </>
        ) : null}

        {visibleError ? (
          <ErrorNotice
            error={visibleError.error}
            fallback="The question could not be answered."
            onRetry={sending ? undefined : () => void ask(visibleError.question, visibleError.conversationId)}
          >
            <p className="text-muted-foreground break-words">Question: “{visibleError.question}”</p>
          </ErrorNotice>
        ) : null}
      </div>

      <form
        className="space-y-2 border-t p-3"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {scopedDocumentIds.length > 0 ? (
          <p className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
            Questions are limited to {scopedDocumentIds.length} selected document
            {scopedDocumentIds.length === 1 ? "" : "s"}.
            <Button type="button" variant="ghost" size="xs" onClick={onClearScope}>
              <X aria-hidden />
              Clear
            </Button>
          </p>
        ) : null}
        {disabledReason ? (
          <p className="text-[11px] text-amber-700 dark:text-amber-400">{disabledReason}</p>
        ) : null}
        <label htmlFor="knowledge-question" className="sr-only">
          Question
        </label>
        <Textarea
          id="knowledge-question"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              submit();
            }
          }}
          placeholder="Ask a question about your documents…"
          rows={2}
          disabled={sending || disabledReason !== null}
          aria-invalid={overLimit || undefined}
          aria-describedby="knowledge-question-hint"
          className="max-h-40 min-h-16 resize-y"
        />
        <div className="flex items-center justify-between gap-2">
          <p id="knowledge-question-hint" className="text-[11px] text-muted-foreground">
            Enter to send · Shift+Enter for a new line ·{" "}
            <span className={overLimit ? "font-medium text-destructive" : "tabular-nums"}>
              {draft.length}/{maxChars}
            </span>
          </p>
          <Button
            type="submit"
            size="sm"
            disabled={sending || disabledReason !== null || draft.trim().length === 0 || overLimit}
          >
            {sending ? (
              <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
            ) : (
              <SendHorizontal aria-hidden />
            )}
            {sending ? "Answering…" : "Ask"}
          </Button>
        </div>
      </form>
    </section>
  );
}
