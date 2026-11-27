import { apiRequest } from "@/lib/api/client";
import type {
  ConversationListResponse,
  ConversationResponse,
  DocumentListResponse,
  DocumentResponse,
  DocumentStatus,
  KnowledgeAnswerResponse,
  KnowledgeQueryRequest,
  KnowledgeStatusResponse,
  MessageListResponse,
} from "@/lib/api/knowledge-types";

/**
 * The API rejects state-changing requests to /documents* and /knowledge* without this header
 * (403 `client_header_required`). It is a CSRF guard, not a secret.
 */
const CLIENT_HEADERS = { "X-DataPilot-Client": "web" } as const;
const JSON_HEADERS = { ...CLIENT_HEADERS, "Content-Type": "application/json" } as const;

const UPLOAD_TIMEOUT_MS = 120_000;
/** A local LLM can take close to two minutes to answer. */
const QUERY_TIMEOUT_MS = 180_000;

function withQuery(path: string, params: Record<string, string | number | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) query.set(key, String(value));
  }
  const qs = query.toString();
  return qs ? `${path}?${qs}` : path;
}

// --- Documents -------------------------------------------------------------------------------

export function listDocuments(
  params?: { limit?: number; offset?: number; status?: DocumentStatus },
  signal?: AbortSignal,
): Promise<DocumentListResponse> {
  return apiRequest<DocumentListResponse>(
    withQuery("/api/v1/documents", {
      limit: params?.limit,
      offset: params?.offset,
      status: params?.status,
    }),
    { signal },
  );
}

export function getDocument(id: string, signal?: AbortSignal): Promise<DocumentResponse> {
  return apiRequest<DocumentResponse>(`/api/v1/documents/${encodeURIComponent(id)}`, { signal });
}

/** Returns 202 with status "uploaded"; extraction and indexing continue in the background. */
export function uploadDocument(file: File, name?: string): Promise<DocumentResponse> {
  const formData = new FormData();
  formData.append("file", file);
  const trimmed = name?.trim();
  if (trimmed) formData.append("name", trimmed);
  // No Content-Type: the browser sets the multipart boundary.
  return apiRequest<DocumentResponse>("/api/v1/documents", {
    method: "POST",
    body: formData,
    headers: CLIENT_HEADERS,
    timeoutMs: UPLOAD_TIMEOUT_MS,
  });
}

export function deleteDocument(id: string): Promise<void> {
  return apiRequest<void>(`/api/v1/documents/${encodeURIComponent(id)}`, {
    method: "DELETE",
    headers: CLIENT_HEADERS,
  });
}

export function reindexDocument(id: string): Promise<DocumentResponse> {
  return apiRequest<DocumentResponse>(`/api/v1/documents/${encodeURIComponent(id)}/reindex`, {
    method: "POST",
    headers: CLIENT_HEADERS,
  });
}

// --- Knowledge -------------------------------------------------------------------------------

export function getKnowledgeStatus(signal?: AbortSignal): Promise<KnowledgeStatusResponse> {
  return apiRequest<KnowledgeStatusResponse>("/api/v1/knowledge/status", { signal });
}

export function queryKnowledge(
  request: KnowledgeQueryRequest,
  signal?: AbortSignal,
): Promise<KnowledgeAnswerResponse> {
  return apiRequest<KnowledgeAnswerResponse>("/api/v1/knowledge/query", {
    method: "POST",
    body: JSON.stringify(request),
    headers: JSON_HEADERS,
    timeoutMs: QUERY_TIMEOUT_MS,
    signal,
  });
}

export function createConversation(title?: string): Promise<ConversationResponse> {
  return apiRequest<ConversationResponse>("/api/v1/knowledge/conversations", {
    method: "POST",
    body: JSON.stringify(title ? { title } : {}),
    headers: JSON_HEADERS,
  });
}

export function listConversations(
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<ConversationListResponse> {
  return apiRequest<ConversationListResponse>(
    withQuery("/api/v1/knowledge/conversations", {
      limit: params?.limit,
      offset: params?.offset,
    }),
    { signal },
  );
}

export function getConversation(id: string, signal?: AbortSignal): Promise<ConversationResponse> {
  return apiRequest<ConversationResponse>(
    `/api/v1/knowledge/conversations/${encodeURIComponent(id)}`,
    { signal },
  );
}

export function listMessages(
  conversationId: string,
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<MessageListResponse> {
  return apiRequest<MessageListResponse>(
    withQuery(`/api/v1/knowledge/conversations/${encodeURIComponent(conversationId)}/messages`, {
      limit: params?.limit ?? 100,
      offset: params?.offset,
    }),
    { signal },
  );
}

export function deleteConversation(id: string): Promise<void> {
  return apiRequest<void>(`/api/v1/knowledge/conversations/${encodeURIComponent(id)}`, {
    method: "DELETE",
    headers: CLIENT_HEADERS,
  });
}
