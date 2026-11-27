"use client";

import { useCallback, useEffect, useState } from "react";

import {
  getKnowledgeStatus,
  listConversations,
  listDocuments,
} from "@/lib/api/knowledge";
import {
  IN_PROGRESS_STATUSES,
  type ConversationResponse,
  type DocumentResponse,
  type KnowledgeStatusResponse,
} from "@/lib/api/knowledge-types";

/** Poll interval while at least one document is being processed. */
export const DOCUMENT_POLL_MS = 2_500;
const DOCUMENT_PAGE_SIZE = 100;
const CONVERSATION_PAGE_SIZE = 50;

export function isDocumentBusy(document: DocumentResponse): boolean {
  return IN_PROGRESS_STATUSES.includes(document.status) || document.status === "deleting";
}

/**
 * Loads the document list and keeps polling every DOCUMENT_POLL_MS only while any document is
 * in a processing state. Polling stops when everything settles, on error, and on unmount.
 */
export function useDocuments() {
  const [documents, setDocuments] = useState<DocumentResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load() {
      try {
        const response = await listDocuments({ limit: DOCUMENT_PAGE_SIZE }, controller.signal);
        if (controller.signal.aborted) return;
        setDocuments(response.items);
        setTotal(response.total);
        setError(null);
        setLoaded(true);
        if (response.items.some(isDocumentBusy)) {
          timer = setTimeout(load, DOCUMENT_POLL_MS);
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(err);
        setLoaded(true);
      }
    }

    void load();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [reloadKey]);

  const reload = useCallback(() => setReloadKey((key) => key + 1), []);

  /** Optimistically insert or replace one document (e.g. right after upload/reindex). */
  const upsert = useCallback((document: DocumentResponse) => {
    setDocuments((previous) => {
      const exists = previous.some((item) => item.id === document.id);
      return exists
        ? previous.map((item) => (item.id === document.id ? document : item))
        : [document, ...previous];
    });
  }, []);

  const remove = useCallback((id: string) => {
    setDocuments((previous) => previous.filter((item) => item.id !== id));
    setTotal((previous) => Math.max(0, previous - 1));
  }, []);

  return { documents, total, loaded, error, reload, upsert, remove };
}

/**
 * Loads GET /knowledge/status. Re-fetches whenever `refreshToken` changes (the caller passes a
 * signature of document ids + statuses, so counts follow processing progress).
 */
export function useKnowledgeStatus(refreshToken: string) {
  const [status, setStatus] = useState<KnowledgeStatusResponse | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    getKnowledgeStatus(controller.signal)
      .then((response) => {
        if (controller.signal.aborted) return;
        setStatus(response);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err);
      });
    return () => controller.abort();
  }, [refreshToken, reloadKey]);

  const reload = useCallback(() => setReloadKey((key) => key + 1), []);
  return { status, error, reload };
}

export function useConversations() {
  const [conversations, setConversations] = useState<ConversationResponse[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    listConversations({ limit: CONVERSATION_PAGE_SIZE }, controller.signal)
      .then((response) => {
        if (controller.signal.aborted) return;
        setConversations(response.items);
        setError(null);
        setLoaded(true);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(err);
        setLoaded(true);
      });
    return () => controller.abort();
  }, [reloadKey]);

  const reload = useCallback(() => setReloadKey((key) => key + 1), []);

  const upsert = useCallback((conversation: ConversationResponse) => {
    setConversations((previous) => [
      conversation,
      ...previous.filter((item) => item.id !== conversation.id),
    ]);
  }, []);

  const remove = useCallback((id: string) => {
    setConversations((previous) => previous.filter((item) => item.id !== id));
  }, []);

  return { conversations, loaded, error, reload, upsert, remove };
}
