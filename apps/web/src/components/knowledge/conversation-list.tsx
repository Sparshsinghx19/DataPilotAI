"use client";

import { useState } from "react";
import { MessageSquare, Plus, Trash2 } from "lucide-react";

import { ConfirmDialog } from "@/components/knowledge/confirm-dialog";
import { ErrorNotice } from "@/components/knowledge/error-notice";
import { Button } from "@/components/ui/button";
import { deleteConversation } from "@/lib/api/knowledge";
import type { ConversationResponse } from "@/lib/api/knowledge-types";
import { formatDate } from "@/lib/formatters";
import { cn } from "@/lib/utils";

interface ConversationListProps {
  conversations: ConversationResponse[];
  loaded: boolean;
  error: unknown;
  onRetry: () => void;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onDeleted: (id: string) => void;
}

export function ConversationList({
  conversations,
  loaded,
  error,
  onRetry,
  selectedId,
  onSelect,
  onDeleted,
}: ConversationListProps) {
  const [pendingDelete, setPendingDelete] = useState<ConversationResponse | null>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);

  async function handleDelete(conversation: ConversationResponse) {
    setDeleteError(null);
    try {
      await deleteConversation(conversation.id);
      onDeleted(conversation.id);
    } catch (err) {
      setDeleteError(err);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Conversations</h2>
        <Button size="sm" variant="outline" onClick={() => onSelect(null)} disabled={selectedId === null}>
          <Plus aria-hidden />
          New
        </Button>
      </div>

      {error ? (
        <ErrorNotice error={error} fallback="Conversations could not be loaded." onRetry={onRetry} />
      ) : null}
      {deleteError ? <ErrorNotice error={deleteError} fallback="The conversation could not be deleted." /> : null}

      {!loaded ? (
        <p role="status" className="text-xs text-muted-foreground">
          Loading conversations…
        </p>
      ) : conversations.length === 0 && !error ? (
        <p className="rounded-lg border border-dashed p-4 text-center text-xs text-muted-foreground">
          No conversations yet. Ask a question to start one.
        </p>
      ) : (
        <ul className="space-y-1" aria-label="Conversations">
          {conversations.map((conversation) => {
            const active = conversation.id === selectedId;
            return (
              <li key={conversation.id} className="group relative">
                <button
                  type="button"
                  onClick={() => onSelect(conversation.id)}
                  aria-current={active ? "true" : undefined}
                  className={cn(
                    "flex w-full items-start gap-2 rounded-md px-2.5 py-2 pr-9 text-left text-xs outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
                    active && "bg-muted font-medium",
                  )}
                >
                  <MessageSquare className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="min-w-0">
                    <span className="block truncate">{conversation.title}</span>
                    <span className="block text-[11px] font-normal text-muted-foreground">
                      {conversation.message_count} messages · {formatDate(conversation.updated_at)}
                    </span>
                  </span>
                </button>
                <Button
                  variant="ghost"
                  size="icon-xs"
                  onClick={() => setPendingDelete(conversation)}
                  aria-label={`Delete conversation ${conversation.title}`}
                  title="Delete conversation"
                  className="absolute top-1.5 right-1.5 hover:text-destructive"
                >
                  <Trash2 aria-hidden />
                </Button>
              </li>
            );
          })}
        </ul>
      )}

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
        title="Delete conversation?"
        description={<>“{pendingDelete?.title}” and all of its messages will be deleted. This cannot be undone.</>}
        confirmLabel="Delete conversation"
        onConfirm={() => {
          if (pendingDelete) void handleDelete(pendingDelete);
          setPendingDelete(null);
        }}
      />
    </div>
  );
}
