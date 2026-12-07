"""Frozen contracts for the knowledge subsystem.

Every knowledge module depends on these types and nothing else from its siblings, so modules
can be built and tested in isolation. Changing a signature here is an architectural change:
update docs/rag-architecture.md in the same change.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID, uuid5

# Server-side allowlist: extension -> canonical content type. Client-supplied MIME types are
# never trusted; the stored content type always comes from this table.
SUPPORTED_EXTENSIONS: dict[str, str] = {
    "pdf": "application/pdf",
    "md": "text/markdown",
    "markdown": "text/markdown",
    "txt": "text/plain",
}

DocumentStatus = Literal[
    "uploaded", "extracting", "extracted", "chunking", "indexing", "indexed", "failed", "deleting"
]
DOCUMENT_STATUSES: tuple[str, ...] = (
    "uploaded",
    "extracting",
    "extracted",
    "chunking",
    "indexing",
    "indexed",
    "failed",
    "deleting",
)
IN_PROGRESS_STATUSES: frozenset[str] = frozenset(
    {"uploaded", "extracting", "extracted", "chunking", "indexing"}
)

# Namespace for deterministic chunk/vector identifiers (never change: ids are persisted).
CHUNK_ID_NAMESPACE = UUID("5b0f6f0e-8d0c-4a59-9a43-6b1f6a1c2d70")


def chunk_uuid(document_id: UUID, checksum_sha256: str, embedding_model: str, index: int) -> UUID:
    """Deterministic chunk id: re-indexing the same content with the same model yields the
    same ids, so vector upserts can never create duplicates."""
    return uuid5(CHUNK_ID_NAMESPACE, f"{document_id}:{checksum_sha256}:{embedding_model}:{index}")


# --------------------------------------------------------------------------------------------
# Errors. ``code`` is stable and client-safe; ``message`` must never contain document text,
# file paths, credentials or raw upstream error bodies.
# --------------------------------------------------------------------------------------------


class KnowledgeError(Exception):
    default_code = "knowledge_error"

    def __init__(self, code: str | None = None, message: str = "") -> None:
        self.code = code or self.default_code
        self.message = message or self.code.replace("_", " ").capitalize() + "."
        super().__init__(self.message)


class StorageError(KnowledgeError):
    """Codes: file_too_large, empty_file, unsupported_file_type, file_type_mismatch,
    invalid_storage_key, file_missing, storage_io_error."""

    default_code = "storage_io_error"


class ExtractionError(KnowledgeError):
    """Codes: pdf_encrypted, pdf_malformed, pdf_too_many_pages, document_empty,
    text_decode_error, binary_content, document_too_large, extraction_timeout."""

    default_code = "extraction_failed"


class EmbeddingError(KnowledgeError):
    """Codes: embedding_model_unavailable, embedding_failed."""

    default_code = "embedding_failed"


class VectorStoreError(KnowledgeError):
    """Codes: vector_store_unavailable, embedding_model_mismatch, vector_store_error."""

    default_code = "vector_store_error"


class LLMError(KnowledgeError):
    """Codes: llm_not_configured, llm_unavailable, llm_timeout, llm_rate_limited,
    llm_invalid_response, llm_auth_failed."""

    default_code = "llm_unavailable"


# --------------------------------------------------------------------------------------------
# Storage & extraction
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StoredFile:
    storage_key: str  # relative, server-generated: documents/<uuid>/original.<ext>
    size_bytes: int
    sha256: str
    extension: str  # normalised, from SUPPORTED_EXTENSIONS
    content_type: str  # from SUPPORTED_EXTENSIONS, never from the client


@dataclass(frozen=True)
class ExtractionLimits:
    max_pages: int
    max_chars: int
    timeout_seconds: float = 120.0


@dataclass(frozen=True)
class TextBlock:
    """A contiguous unit of extracted text with citation coordinates.

    PDF: one or more blocks per page (``page_number`` 1-based, ``section_path`` empty).
    Markdown: one block per section (``page_number`` None, ``section_path`` heading trail).
    TXT: paragraphs grouped into blocks (``page_number`` None, ``section_path`` empty).
    """

    text: str
    page_number: int | None = None
    section_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExtractedDocument:
    blocks: list[TextBlock]
    page_count: int | None
    char_count: int
    metadata: dict[str, Any] = field(default_factory=dict)  # JSON-safe, no paths/content


# --------------------------------------------------------------------------------------------
# Chunking & embeddings
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ChunkDraft:
    chunk_index: int
    content: str
    page_number: int | None
    section_path: tuple[str, ...]
    char_count: int
    token_count: int


class TokenCounter(Protocol):
    def count_tokens(self, text: str) -> int: ...


class EmbeddingProvider(TokenCounter, Protocol):
    """Blocking (CPU-bound) API. Async callers must use ``asyncio.to_thread``.

    Vectors are L2-normalised so cosine similarity == dot product.
    """

    @property
    def model_id(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    @property
    def is_loaded(self) -> bool: ...

    @property
    def max_input_tokens(self) -> int | None:
        """Longest input the model embeds without truncation (None = unknown/unbounded).
        Ingestion caps the effective chunk size to this value."""
        ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


# --------------------------------------------------------------------------------------------
# Vector store
# --------------------------------------------------------------------------------------------

VectorMetadata = dict[str, str | int | float | bool]


@dataclass(frozen=True)
class VectorRecord:
    vector_id: str  # == str(chunk_id)
    workspace_id: str  # tenant scope; required on every record
    document_id: str
    chunk_id: str
    embedding: list[float]
    metadata: VectorMetadata


@dataclass(frozen=True)
class VectorHit:
    vector_id: str
    document_id: str
    chunk_id: str
    similarity: float  # cosine similarity in [-1, 1]
    metadata: VectorMetadata


class VectorStore(Protocol):
    """Blocking API (local ChromaDB). Async callers must use ``asyncio.to_thread``.

    Single-process writer: the ingestion runner serialises writes.

    Tenant isolation (architecture D26): every read, count and delete takes a **required**
    ``workspace_id`` and implementations must filter by it; there is no unscoped query.
    ``count()`` is a global diagnostic for health probes only and is never shown to tenants.
    """

    def ensure_compatible(self, model_id: str, dimension: int) -> None: ...

    def upsert(self, records: Sequence[VectorRecord]) -> None: ...

    def query(
        self,
        workspace_id: str,
        embedding: Sequence[float],
        top_k: int,
        document_ids: Sequence[str] | None = None,
    ) -> list[VectorHit]: ...

    def delete_document(self, workspace_id: str, document_id: str) -> None: ...

    def count_document(self, workspace_id: str, document_id: str) -> int: ...

    def count_workspace(self, workspace_id: str) -> int: ...

    def count(self) -> int: ...


def require_workspace_id(workspace_id: str) -> str:
    """Guard for vector-store implementations: an empty scope must never mean "all"."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("workspace_id is required for vector store operations")
    return workspace_id


# --------------------------------------------------------------------------------------------
# LLM
# --------------------------------------------------------------------------------------------

ChatRole = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class ChatMessage:
    role: ChatRole
    content: str


@dataclass(frozen=True)
class ChatRequest:
    messages: list[ChatMessage]
    temperature: float
    max_tokens: int
    # Optional OpenAI-style structured output, e.g. {"type": "json_schema", "json_schema": {...}}
    # or {"type": "json_object"}. Providers that cannot honour it may ignore it; callers must
    # still validate the content.
    response_format: dict[str, Any] | None = None
    # Reasoning models: False disables thinking, True enables it, None keeps the model default.
    # Providers without a thinking switch ignore it.
    think: bool | None = None


@dataclass(frozen=True)
class ChatResult:
    content: str
    model: str
    latency_ms: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    thinking_chars: int | None = None  # reasoning text produced (not part of content)


class LLMProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def complete(self, request: ChatRequest) -> ChatResult: ...

    async def health_check(self) -> None:
        """Raise LLMError if the provider cannot currently serve requests."""
        ...


# --------------------------------------------------------------------------------------------
# Retrieval & generation (public service contract; Milestone 3 reuses retrieval)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievedSource:
    source_id: str  # "S1", "S2", ... in rank order
    chunk_id: UUID
    document_id: UUID
    document_name: str
    original_filename: str
    chunk_index: int
    page_number: int | None
    section_path: tuple[str, ...]
    content: str  # canonical chunk text from PostgreSQL
    similarity: float


@dataclass(frozen=True)
class RetrievalDiagnostics:
    top_k: int
    min_similarity: float
    candidates: int  # hits returned by the vector store
    discarded_stale: int  # hits with no matching indexed chunk in PostgreSQL
    discarded_low_similarity: int
    discarded_context_budget: int
    returned: int
    embedding_ms: float
    search_ms: float
    validation_ms: float


@dataclass(frozen=True)
class RetrievalResult:
    query: str
    sources: list[RetrievedSource]
    diagnostics: RetrievalDiagnostics


@dataclass(frozen=True)
class HistoryTurn:
    role: Literal["user", "assistant"]
    content: str


AnswerStatus = Literal["answered", "insufficient_context", "retrieval_only"]


@dataclass(frozen=True)
class GroundedAnswer:
    status: AnswerStatus
    answer: str
    sources: list[RetrievedSource]  # everything given to the model
    cited: list[RetrievedSource]  # subset actually cited, in order of first citation
    unknown_citations: list[str]  # identifiers the model invented (removed from answer)
    retrieval: RetrievalDiagnostics
    llm: ChatResult | None  # None when no LLM call was made (insufficient context)
    generation_ms: float = 0.0
    created_at: datetime | None = None
