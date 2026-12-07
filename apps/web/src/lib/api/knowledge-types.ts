/**
 * TypeScript mirrors of the documents / Knowledge Assistant API schemas
 * (apps/api/app/schemas/knowledge.py). Field names stay snake_case; keep both in sync.
 */

export type DocumentStatus =
  | "uploaded"
  | "extracting"
  | "extracted"
  | "chunking"
  | "indexing"
  | "indexed"
  | "failed"
  | "deleting";

/** Mirrors IN_PROGRESS_STATUSES in apps/api/app/knowledge/types.py. */
export const IN_PROGRESS_STATUSES: readonly DocumentStatus[] = [
  "uploaded",
  "extracting",
  "extracted",
  "chunking",
  "indexing",
];

export interface DocumentResponse {
  id: string;
  name: string;
  original_filename: string;
  content_type: string;
  file_extension: string;
  file_size_bytes: number;
  checksum_sha256: string;
  page_count: number | null;
  char_count: number | null;
  status: DocumentStatus;
  error_code: string | null;
  error_stage: string | null;
  error_message: string | null;
  chunk_count: number;
  embedding_model: string | null;
  indexed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DocumentListResponse {
  items: DocumentResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface Citation {
  source_id: string;
  document_id: string;
  document_name: string;
  original_filename: string;
  chunk_id: string;
  chunk_index: number;
  page_number: number | null;
  section: string | null;
  excerpt: string;
  similarity: number;
}

export interface TokenUsage {
  prompt_tokens: number | null;
  completion_tokens: number | null;
}

export interface AnswerTimings {
  retrieval_ms: number;
  generation_ms: number;
}

export interface KnowledgeQueryRequest {
  question: string;
  conversation_id?: string | null;
  document_ids?: string[] | null;
  top_k?: number | null;
}

/** `retrieval_only`: external AI is off for the workspace; the answer lists matching passages. */
export type AnswerStatus = "answered" | "insufficient_context" | "retrieval_only";

export interface KnowledgeAnswerResponse {
  status: AnswerStatus;
  answer: string;
  citations: Citation[];
  sources: Citation[];
  unknown_citations_removed: number;
  conversation_id: string | null;
  user_message_id: string | null;
  assistant_message_id: string | null;
  model: string | null;
  usage: TokenUsage;
  timings: AnswerTimings;
}

export interface ConversationCreateRequest {
  title?: string | null;
}

export interface ConversationResponse {
  id: string;
  title: string;
  message_count: number;
  created_at: string;
  updated_at: string;
}

export interface ConversationListResponse {
  items: ConversationResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface MessageResponse {
  id: string;
  conversation_id: string;
  role: "user" | "assistant";
  content: string;
  status: AnswerStatus | null;
  citations: Citation[];
  created_at: string;
}

export interface MessageListResponse {
  items: MessageResponse[];
  total: number;
  limit: number;
  offset: number;
}

export type ComponentState = "ok" | "not_loaded" | "not_configured" | "unavailable" | "error";

export interface EmbeddingStatus {
  status: ComponentState;
  model: string;
  dimension: number | null;
}

export interface VectorStoreStatus {
  status: ComponentState;
  collection: string;
  vector_count: number | null;
}

export interface LLMStatus {
  status: ComponentState;
  model: string | null;
  endpoint_host: string | null;
}

export interface DocumentCounts {
  total: number;
  indexed: number;
  processing: number;
  failed: number;
  chunks: number;
}

export interface KnowledgeLimits {
  max_upload_bytes: number;
  supported_extensions: string[];
  default_top_k: number;
  max_top_k: number;
  min_similarity: number;
  chunk_size_tokens: number;
  chunk_overlap_tokens: number;
  question_max_chars: number;
}

export interface KnowledgeStatusResponse {
  embedding: EmbeddingStatus;
  vector_store: VectorStoreStatus;
  llm: LLMStatus;
  documents: DocumentCounts;
  limits: KnowledgeLimits;
}
