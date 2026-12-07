"""API contracts for documents and the Knowledge Assistant (Milestone 2).

Storage keys, filesystem paths, vector internals and raw exception text are never exposed.
Mirrored in apps/web/src/lib/api/knowledge-types.ts; keep both in sync.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.knowledge.types import DocumentStatus

# Client-safe explanations for persisted error codes (the code itself is also returned).
DOCUMENT_ERROR_MESSAGES: dict[str, str] = {
    "pdf_encrypted": "The PDF is encrypted. Remove the password protection and upload it again.",
    "pdf_malformed": "The PDF could not be read. It may be corrupted.",
    "pdf_too_many_pages": "The PDF has more pages than the configured limit.",
    "document_empty": "No extractable text was found. Scanned PDFs (images) are not supported.",
    "text_decode_error": "The file is not valid UTF-8 text.",
    "binary_content": "The file contains binary data and is not a text document.",
    "document_too_large": "The extracted text exceeds the configured size limit.",
    "chunk_quota_exceeded": "Indexing this document would exceed the workspace's indexed-chunk "
    "limit. Delete documents you no longer need, then re-index.",
    "extraction_timeout": "Text extraction took too long and was stopped.",
    "extraction_failed": "Text extraction failed.",
    "file_missing": "The stored file is missing. Delete the document and upload it again.",
    "embedding_model_unavailable": (
        "The embedding model could not be loaded. Try re-indexing later."
    ),
    "embedding_failed": "Embedding generation failed. Try re-indexing.",
    "vector_store_unavailable": "The vector index is unavailable. Try re-indexing later.",
    "embedding_model_mismatch": (
        "The vector index uses a different embedding model. An administrator must set a "
        "new CHROMA_COLLECTION_NAME and re-index all documents."
    ),
    "vector_store_error": "Writing to the vector index failed. Try re-indexing.",
    "index_inconsistent": "The vector index does not match the stored chunks. Try re-indexing.",
    "processing_interrupted": (
        "Processing was interrupted (the server restarted). Re-index to retry."
    ),
    "internal_error": "An unexpected error occurred while processing the document.",
}


# --------------------------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------------------------


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    original_filename: str
    content_type: str
    file_extension: str
    file_size_bytes: int
    checksum_sha256: str
    page_count: int | None
    char_count: int | None
    status: DocumentStatus
    error_code: str | None
    error_stage: str | None
    error_message: str | None = Field(
        default=None, description="Human-readable explanation of error_code."
    )
    chunk_count: int
    embedding_model: str | None
    indexed_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, document: object) -> "DocumentResponse":
        response = cls.model_validate(document)
        if response.error_code:
            response.error_message = DOCUMENT_ERROR_MESSAGES.get(
                response.error_code, DOCUMENT_ERROR_MESSAGES["internal_error"]
            )
        return response


class DocumentListResponse(BaseModel):
    items: list[DocumentResponse]
    total: int
    limit: int
    offset: int


# --------------------------------------------------------------------------------------------
# Citations & answers
# --------------------------------------------------------------------------------------------


class CitationResponse(BaseModel):
    """A source as resolved from server-side metadata (never from LLM output)."""

    source_id: str = Field(description="Identifier used in the answer text, e.g. 'S1'.")
    document_id: UUID
    document_name: str
    original_filename: str
    chunk_id: UUID
    chunk_index: int
    page_number: int | None
    section: str | None = Field(description="Heading path joined with ' › ', if any.")
    excerpt: str = Field(description="Supporting text from the canonical chunk (bounded).")
    similarity: float


class TokenUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class AnswerTimings(BaseModel):
    retrieval_ms: float
    generation_ms: float


class KnowledgeQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=10_000)
    conversation_id: UUID | None = Field(
        default=None, description="Persist the exchange in this conversation and use its history."
    )
    document_ids: list[UUID] | None = Field(
        default=None, max_length=50, description="Restrict retrieval to these documents."
    )
    top_k: int | None = Field(default=None, ge=1, le=10)

    @field_validator("question")
    @classmethod
    def _strip_question(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Question must not be blank.")
        return stripped


class KnowledgeAnswerResponse(BaseModel):
    status: Literal["answered", "insufficient_context", "retrieval_only"]
    answer: str
    citations: list[CitationResponse] = Field(description="Sources cited in the answer.")
    sources: list[CitationResponse] = Field(description="All sources provided to the model.")
    unknown_citations_removed: int = 0
    conversation_id: UUID | None = None
    user_message_id: UUID | None = None
    assistant_message_id: UUID | None = None
    model: str | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    timings: AnswerTimings


# --------------------------------------------------------------------------------------------
# Conversations
# --------------------------------------------------------------------------------------------


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)


class ConversationResponse(BaseModel):
    id: UUID
    title: str
    message_count: int
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(BaseModel):
    items: list[ConversationResponse]
    total: int
    limit: int
    offset: int


class MessageResponse(BaseModel):
    id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: Literal["answered", "insufficient_context", "retrieval_only"] | None
    citations: list[CitationResponse]
    created_at: datetime


class MessageListResponse(BaseModel):
    items: list[MessageResponse]
    total: int
    limit: int
    offset: int


# --------------------------------------------------------------------------------------------
# Diagnostics
# --------------------------------------------------------------------------------------------

ComponentState = Literal["ok", "not_loaded", "not_configured", "unavailable", "error"]


class EmbeddingStatus(BaseModel):
    status: ComponentState
    model: str
    dimension: int | None


class VectorStoreStatus(BaseModel):
    status: ComponentState
    collection: str
    vector_count: int | None


class LLMStatus(BaseModel):
    status: ComponentState
    model: str | None
    endpoint_host: str | None = Field(description="Host of the configured endpoint, no path.")


class DocumentCounts(BaseModel):
    total: int
    indexed: int
    processing: int
    failed: int
    chunks: int


class KnowledgeLimits(BaseModel):
    max_upload_bytes: int
    supported_extensions: list[str]
    default_top_k: int
    max_top_k: int
    min_similarity: float
    chunk_size_tokens: int
    chunk_overlap_tokens: int
    question_max_chars: int


class KnowledgeStatusResponse(BaseModel):
    embedding: EmbeddingStatus
    vector_store: VectorStoreStatus
    llm: LLMStatus
    documents: DocumentCounts
    limits: KnowledgeLimits
