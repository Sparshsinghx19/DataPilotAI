"""Local persistent ChromaDB vector store.

Design notes (verified against chromadb 1.5.9):

- Distance: the collection is created with ``configuration={"hnsw": {"space": "cosine"}}``;
  Chroma then returns cosine *distance*, and ``similarity = 1 - distance``.
- No embedding function: ``embedding_function=None`` is passed, so Chroma stores a
  ``legacy`` embedding-function config and never downloads its default ONNX model. Vectors
  always come from our ``EmbeddingProvider``.
- Compatibility metadata: ``Collection.modify(metadata=...)`` *replaces* the whole metadata
  mapping, so the existing metadata is merged before writing ``embedding_model`` and
  ``embedding_dimension``.
- Concurrency: one client and collection per instance, every call serialised by a
  ``threading.Lock``. Local Chroma is single-process: multiple processes writing to the same
  ``persist_dir`` are unsupported.

Errors are mapped to ``VectorStoreError`` with stable codes; messages never include paths,
and only the exception type is logged.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

import chromadb
import chromadb.config
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection

from app.knowledge.types import (
    VectorHit,
    VectorMetadata,
    VectorRecord,
    VectorStoreError,
    require_workspace_id,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_MODEL_KEY = "embedding_model"
_DIMENSION_KEY = "embedding_dimension"
_FALLBACK_BATCH_SIZE = 1000


def _clean_metadata(record: VectorRecord) -> dict[str, str | int | float | bool]:
    metadata: dict[str, str | int | float | bool] = {
        key: value
        for key, value in record.metadata.items()
        if isinstance(value, str | int | float | bool)
    }
    metadata["workspace_id"] = require_workspace_id(record.workspace_id)
    metadata["document_id"] = record.document_id
    metadata["chunk_id"] = record.chunk_id
    return metadata


def _scoped(workspace_id: str, document_filter: dict[str, Any] | None = None) -> dict[str, Any]:
    scope: dict[str, Any] = {"workspace_id": require_workspace_id(workspace_id)}
    return scope if document_filter is None else {"$and": [scope, document_filter]}


class ChromaVectorStore:
    """``VectorStore`` backed by a ``chromadb.PersistentClient`` (blocking API)."""

    def __init__(self, persist_dir: Path, collection_name: str) -> None:
        self._persist_dir = persist_dir
        self._collection_name = collection_name
        self._client: ClientAPI | None = None
        self._collection: Collection | None = None
        self._max_batch_size: int | None = None
        self._lock = threading.Lock()

    # -- internals (call with the lock held) ---------------------------------------------------

    def _get_collection(self) -> Collection:
        if self._collection is not None:
            return self._collection
        try:
            self._persist_dir.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(
                path=str(self._persist_dir),
                settings=chromadb.config.Settings(anonymized_telemetry=False, allow_reset=False),
            )
            collection = client.get_or_create_collection(
                name=self._collection_name,
                configuration={"hnsw": {"space": "cosine"}},
                embedding_function=None,
            )
            try:
                max_batch = int(client.get_max_batch_size())
            except Exception:
                max_batch = _FALLBACK_BATCH_SIZE
        except Exception as exc:
            logger.warning(
                "Vector store could not be opened", extra={"error_type": type(exc).__name__}
            )
            raise VectorStoreError("vector_store_unavailable") from exc
        self._client = client
        self._collection = collection
        self._max_batch_size = max(1, max_batch)
        return collection

    def _run(self, operation: str, func: Callable[[Collection], _T]) -> _T:
        with self._lock:
            collection = self._get_collection()
            try:
                return func(collection)
            except VectorStoreError:
                raise
            except OSError as exc:
                logger.warning(
                    "Vector store I/O failure",
                    extra={"operation": operation, "error_type": type(exc).__name__},
                )
                raise VectorStoreError("vector_store_unavailable") from exc
            except Exception as exc:
                logger.warning(
                    "Vector store operation failed",
                    extra={"operation": operation, "error_type": type(exc).__name__},
                )
                raise VectorStoreError("vector_store_error") from exc

    # -- VectorStore ----------------------------------------------------------------------------

    def ensure_compatible(self, model_id: str, dimension: int) -> None:
        def check(collection: Collection) -> None:
            existing: dict[str, Any] = dict(collection.metadata or {})
            if _MODEL_KEY in existing or _DIMENSION_KEY in existing:
                if existing.get(_MODEL_KEY) != model_id or existing.get(_DIMENSION_KEY) != (
                    dimension
                ):
                    raise VectorStoreError("embedding_model_mismatch")
                return
            # modify() replaces the metadata mapping, so merge what is already there.
            existing[_MODEL_KEY] = model_id
            existing[_DIMENSION_KEY] = dimension
            collection.modify(metadata=existing)

        self._run("ensure_compatible", check)

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        if not records:
            return

        def write(collection: Collection) -> None:
            batch_size = self._max_batch_size or _FALLBACK_BATCH_SIZE
            for start in range(0, len(records), batch_size):
                batch = records[start : start + batch_size]
                embeddings: list[Sequence[float]] = [[float(v) for v in r.embedding] for r in batch]
                collection.upsert(
                    ids=[r.vector_id for r in batch],
                    embeddings=embeddings,
                    metadatas=[_clean_metadata(r) for r in batch],
                )

        self._run("upsert", write)

    def query(
        self,
        workspace_id: str,
        embedding: Sequence[float],
        top_k: int,
        document_ids: Sequence[str] | None = None,
    ) -> list[VectorHit]:
        where = _scoped(workspace_id)
        if top_k <= 0:
            return []
        if document_ids is not None:
            ids = list(dict.fromkeys(document_ids))
            if not ids:
                return []
            where = _scoped(
                workspace_id,
                {"document_id": ids[0]} if len(ids) == 1 else {"document_id": {"$in": ids}},
            )

        def search(collection: Collection) -> list[VectorHit]:
            if collection.count() == 0:
                return []
            query_embeddings: list[Sequence[float]] = [[float(v) for v in embedding]]
            result = collection.query(
                query_embeddings=query_embeddings,
                n_results=top_k,
                where=where,
                include=["metadatas", "distances"],
            )
            ids_rows = result.get("ids") or [[]]
            distance_rows = result.get("distances") or [[]]
            metadata_rows = result.get("metadatas") or [[]]
            hits: list[VectorHit] = []
            for index, vector_id in enumerate(ids_rows[0]):
                raw_metadata = metadata_rows[0][index] if index < len(metadata_rows[0]) else None
                metadata: VectorMetadata = {
                    key: value
                    for key, value in dict(raw_metadata or {}).items()
                    if isinstance(value, str | int | float | bool)
                }
                hits.append(
                    VectorHit(
                        vector_id=str(vector_id),
                        document_id=str(metadata.get("document_id", "")),
                        chunk_id=str(metadata.get("chunk_id", vector_id)),
                        similarity=1.0 - float(distance_rows[0][index]),
                        metadata=metadata,
                    )
                )
            hits.sort(key=lambda hit: hit.similarity, reverse=True)
            return hits

        return self._run("query", search)

    def delete_document(self, workspace_id: str, document_id: str) -> None:
        where = _scoped(workspace_id, {"document_id": document_id})
        self._run("delete_document", lambda collection: collection.delete(where=where))

    def _count_where(self, operation: str, where: dict[str, Any]) -> int:
        def count_ids(collection: Collection) -> int:
            result = collection.get(where=where, include=[])
            return len(result.get("ids") or [])

        return self._run(operation, count_ids)

    def count_document(self, workspace_id: str, document_id: str) -> int:
        return self._count_where(
            "count_document", _scoped(workspace_id, {"document_id": document_id})
        )

    def count_workspace(self, workspace_id: str) -> int:
        return self._count_where("count_workspace", _scoped(workspace_id))

    def count(self) -> int:
        return self._run("count", lambda collection: int(collection.count()))

    # -- lifecycle ------------------------------------------------------------------------------

    def close(self) -> None:
        """Release the client (file handles). The instance reopens lazily if used again."""
        with self._lock:
            client, self._client, self._collection = self._client, None, None
            if client is None:
                return
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    logger.warning(
                        "Vector store close failed", extra={"error_type": type(exc).__name__}
                    )
