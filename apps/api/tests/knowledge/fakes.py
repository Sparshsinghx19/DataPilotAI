"""Deterministic fakes for the knowledge contracts (no model downloads, no network).

- ``HashingEmbeddings``: bag-of-words feature hashing, L2-normalised. Texts sharing words
  get high cosine similarity, which is enough to exercise retrieval ranking honestly.
- ``InMemoryVectorStore``: exact cosine search implementing the ``VectorStore`` protocol.
- ``ScriptedLLM``: returns queued replies or raises queued errors; records requests.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Sequence

from app.knowledge.types import (
    ChatRequest,
    ChatResult,
    LLMError,
    VectorHit,
    VectorRecord,
    VectorStoreError,
    require_workspace_id,
)

_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "before",
        "by",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "should",
        "the",
        "to",
        "what",
        "when",
        "which",
        "with",
        "you",
        "do",
        "does",
        "my",
        "our",
        "we",
        "this",
        "that",
        "these",
        "those",
    ]
)


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS]


class HashingEmbeddings:
    def __init__(self, dimension: int = 256, model_id: str = "test/hashing-256") -> None:
        self._dimension = dimension
        self._model_id = model_id
        self.document_calls = 0
        self.query_calls = 0

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def is_loaded(self) -> bool:
        return True

    @property
    def max_input_tokens(self) -> int | None:
        return None

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for word in words(text):
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % self._dimension] += 1.0
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else vector

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_calls += 1
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls += 1
        return self._embed(text)


class InMemoryVectorStore:
    def __init__(self) -> None:
        self.records: dict[str, VectorRecord] = {}
        self.model_id: str | None = None
        self.dimension: int | None = None
        self.fail_on_upsert = False
        self.fail_on_query = False

    def ensure_compatible(self, model_id: str, dimension: int) -> None:
        if self.model_id is None:
            self.model_id, self.dimension = model_id, dimension
        elif (self.model_id, self.dimension) != (model_id, dimension):
            raise VectorStoreError("embedding_model_mismatch")

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        if self.fail_on_upsert:
            raise VectorStoreError("vector_store_unavailable")
        for record in records:
            self.records[record.vector_id] = record

    def query(
        self,
        workspace_id: str,
        embedding: Sequence[float],
        top_k: int,
        document_ids: Sequence[str] | None = None,
    ) -> list[VectorHit]:
        require_workspace_id(workspace_id)
        if self.fail_on_query:
            raise VectorStoreError("vector_store_unavailable")
        allowed = set(document_ids) if document_ids is not None else None
        scored = [
            (sum(a * b for a, b in zip(embedding, r.embedding, strict=True)), r)
            for r in self.records.values()
            if r.workspace_id == workspace_id and (allowed is None or r.document_id in allowed)
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            VectorHit(
                vector_id=r.vector_id,
                document_id=r.document_id,
                chunk_id=r.chunk_id,
                similarity=score,
                metadata=r.metadata,
            )
            for score, r in scored[:top_k]
        ]

    def delete_document(self, workspace_id: str, document_id: str) -> None:
        require_workspace_id(workspace_id)
        for key in [
            k
            for k, r in self.records.items()
            if r.workspace_id == workspace_id and r.document_id == document_id
        ]:
            del self.records[key]

    def count_document(self, workspace_id: str, document_id: str) -> int:
        require_workspace_id(workspace_id)
        return sum(
            1
            for r in self.records.values()
            if r.workspace_id == workspace_id and r.document_id == document_id
        )

    def count_workspace(self, workspace_id: str) -> int:
        require_workspace_id(workspace_id)
        return sum(1 for r in self.records.values() if r.workspace_id == workspace_id)

    def document_vector_count(self, document_id: str) -> int:
        """Test helper: vectors for a document in *any* workspace (leak detection)."""
        return sum(1 for r in self.records.values() if r.document_id == document_id)

    def count(self) -> int:
        return len(self.records)


Reply = str | LLMError | ChatResult | Callable[[ChatRequest], str]


class ScriptedLLM:
    def __init__(self, *replies: Reply, model: str = "test-llm") -> None:
        self._replies: list[Reply] = list(replies)
        self._model = model
        self.requests: list[ChatRequest] = []
        self.healthy = True

    @property
    def model(self) -> str:
        return self._model

    def queue(self, *replies: Reply) -> None:
        self._replies.extend(replies)

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        if not self._replies:
            raise AssertionError("ScriptedLLM called with no queued reply")
        reply = self._replies.pop(0)
        if isinstance(reply, LLMError):
            raise reply
        if isinstance(reply, ChatResult):
            return reply
        content = reply(request) if callable(reply) else reply
        return ChatResult(
            content=content,
            model=self._model,
            latency_ms=1.0,
            prompt_tokens=sum(len(m.content.split()) for m in request.messages),
            completion_tokens=len(content.split()),
            finish_reason="stop",
        )

    async def health_check(self) -> None:
        if not self.healthy:
            raise LLMError("llm_unavailable")
