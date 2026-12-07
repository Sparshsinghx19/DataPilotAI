"""PostgreSQL + pgvector vector store (production backend, P1).

Design notes:

- Vectors live in ``knowledge_vectors`` (migration 0015) next to the system of record, so they
  share its backups, its TLS connection and its tenant model. ``workspace_id`` references
  ``workspaces`` with ``ON DELETE CASCADE``.
- Search is an **exact** cosine scan restricted to one workspace (``WHERE workspace_id = ...``
  on a b-tree index). No approximate index is used: an HNSW/IVF index applies the workspace
  filter after the approximate search and can silently return fewer hits; workspaces are
  bounded by ``QUOTA_MAX_CHUNKS``, so the exact scan is cheap and always complete.
- Vectors are L2-normalised by the embedding provider, so ``1 - (a <=> b)`` is the cosine
  similarity, the same value the Chroma store reports.
- The column is an unconstrained ``vector``; the model id and dimension are recorded in
  ``knowledge_vector_settings`` and checked by ``ensure_compatible`` (mixing models is refused).
- The ``VectorStore`` protocol is blocking (callers use ``asyncio.to_thread``), so this store
  uses its own synchronous psycopg connection, serialised by a lock and re-opened on failure.

Errors map to ``VectorStoreError`` with stable codes; messages never include connection data.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from app.knowledge.types import (
    VectorHit,
    VectorMetadata,
    VectorRecord,
    VectorStoreError,
    require_workspace_id,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
# Same DDL as migration 0015 (kept in step); used by app.knowledge.pgvector_setup.
SCHEMA_DDL = (
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE IF NOT EXISTS knowledge_vectors (
        vector_id text PRIMARY KEY,
        workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        document_id text NOT NULL,
        chunk_id text NOT NULL,
        embedding vector NOT NULL,
        metadata jsonb NOT NULL DEFAULT '{}'::jsonb
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_knowledge_vectors_workspace_document "
    "ON knowledge_vectors (workspace_id, document_id)",
    """
    CREATE TABLE IF NOT EXISTS knowledge_vector_settings (
        key text PRIMARY KEY,
        value text NOT NULL
    )
    """,
)
_BATCH = 200


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _metadata(record: VectorRecord) -> dict[str, str | int | float | bool]:
    metadata: dict[str, str | int | float | bool] = {
        key: value
        for key, value in record.metadata.items()
        if isinstance(value, str | int | float | bool)
    }
    metadata["workspace_id"] = require_workspace_id(record.workspace_id)
    metadata["document_id"] = record.document_id
    metadata["chunk_id"] = record.chunk_id
    return metadata


class PgVectorStore:
    def __init__(self, conninfo: Callable[[], dict[str, Any]], *, connect_timeout: float) -> None:
        self._conninfo = conninfo
        self._connect_timeout = connect_timeout
        self._connection: Any | None = None
        self._lock = threading.Lock()

    def _connect(self) -> Any:
        import psycopg

        if self._connection is None or self._connection.closed:
            self._connection = psycopg.connect(
                **self._conninfo(),
                autocommit=True,
                connect_timeout=max(1, int(self._connect_timeout)),
                # Safe behind transaction-mode poolers (no server-side prepared statements).
                prepare_threshold=None,
            )
        return self._connection

    def _run(self, operation: str, func: Callable[[Any], _T]) -> _T:
        import psycopg

        with self._lock:
            for attempt in (1, 2):
                try:
                    return func(self._connect())
                except VectorStoreError:
                    raise
                except psycopg.OperationalError as exc:
                    # A dropped connection (idle timeout, compute restart) is retried once.
                    self._discard()
                    if attempt == 2:
                        logger.warning(
                            "Vector store operation failed",
                            extra={"operation": operation, "error_type": type(exc).__name__},
                        )
                        raise VectorStoreError("vector_store_unavailable") from exc
                except psycopg.errors.UndefinedTable as exc:
                    raise VectorStoreError("vector_store_unavailable") from exc
                except Exception as exc:
                    logger.warning(
                        "Vector store operation failed",
                        extra={"operation": operation, "error_type": type(exc).__name__},
                    )
                    raise VectorStoreError("vector_store_error") from exc
        raise VectorStoreError("vector_store_error")  # pragma: no cover - loop always returns

    def _discard(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            with contextlib.suppress(Exception):  # closing a broken connection
                connection.close()

    # -- VectorStore ----------------------------------------------------------------------------

    def ensure_compatible(self, model_id: str, dimension: int) -> None:
        def check(conn: Any) -> None:
            rows = dict(conn.execute("SELECT key, value FROM knowledge_vector_settings").fetchall())
            if rows:
                if rows.get("embedding_model") != model_id or rows.get(
                    "embedding_dimension"
                ) != str(dimension):
                    raise VectorStoreError("embedding_model_mismatch")
                return
            with conn.transaction():
                conn.execute(
                    "INSERT INTO knowledge_vector_settings (key, value) VALUES "
                    "('embedding_model', %s), ('embedding_dimension', %s) "
                    "ON CONFLICT (key) DO NOTHING",
                    (model_id, str(dimension)),
                )

        self._run("ensure_compatible", check)

    def upsert(self, records: Sequence[VectorRecord]) -> None:
        if not records:
            return

        def write(conn: Any) -> None:
            with conn.transaction(), conn.cursor() as cursor:
                for start in range(0, len(records), _BATCH):
                    batch = records[start : start + _BATCH]
                    cursor.executemany(
                        "INSERT INTO knowledge_vectors "
                        "(vector_id, workspace_id, document_id, chunk_id, embedding, metadata) "
                        "VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb) "
                        "ON CONFLICT (vector_id) DO UPDATE SET "
                        "workspace_id = EXCLUDED.workspace_id, "
                        "document_id = EXCLUDED.document_id, chunk_id = EXCLUDED.chunk_id, "
                        "embedding = EXCLUDED.embedding, metadata = EXCLUDED.metadata",
                        [
                            (
                                r.vector_id,
                                require_workspace_id(r.workspace_id),
                                r.document_id,
                                r.chunk_id,
                                _vector_literal(r.embedding),
                                json.dumps(_metadata(r)),
                            )
                            for r in batch
                        ],
                    )

        self._run("upsert", write)

    def query(
        self,
        workspace_id: str,
        embedding: Sequence[float],
        top_k: int,
        document_ids: Sequence[str] | None = None,
    ) -> list[VectorHit]:
        workspace = require_workspace_id(workspace_id)
        if top_k <= 0:
            return []
        ids: list[str] | None = None
        if document_ids is not None:
            ids = list(dict.fromkeys(document_ids))
            if not ids:
                return []

        def search(conn: Any) -> list[VectorHit]:
            sql = (
                "SELECT vector_id, document_id, chunk_id, metadata, "
                "1 - (embedding <=> %(q)s::vector) AS similarity "
                "FROM knowledge_vectors WHERE workspace_id = %(ws)s"
            )
            params: dict[str, Any] = {"q": _vector_literal(embedding), "ws": workspace}
            if ids is not None:
                sql += " AND document_id = ANY(%(ids)s)"
                params["ids"] = ids
            sql += " ORDER BY embedding <=> %(q)s::vector LIMIT %(k)s"
            params["k"] = top_k
            hits: list[VectorHit] = []
            for vector_id, document_id, chunk_id, raw, similarity in conn.execute(sql, params):
                metadata: VectorMetadata = {
                    key: value
                    for key, value in dict(raw or {}).items()
                    if isinstance(value, str | int | float | bool)
                }
                hits.append(
                    VectorHit(
                        vector_id=str(vector_id),
                        document_id=str(document_id),
                        chunk_id=str(chunk_id),
                        similarity=float(similarity),
                        metadata=metadata,
                    )
                )
            return hits

        return self._run("query", search)

    def delete_document(self, workspace_id: str, document_id: str) -> None:
        workspace = require_workspace_id(workspace_id)
        self._run(
            "delete_document",
            lambda conn: conn.execute(
                "DELETE FROM knowledge_vectors WHERE workspace_id = %s AND document_id = %s",
                (workspace, document_id),
            ),
        )

    def _count(self, operation: str, sql: str, params: tuple[Any, ...]) -> int:
        return self._run(operation, lambda conn: int(conn.execute(sql, params).fetchone()[0]))

    def count_document(self, workspace_id: str, document_id: str) -> int:
        return self._count(
            "count_document",
            "SELECT count(*) FROM knowledge_vectors WHERE workspace_id = %s AND document_id = %s",
            (require_workspace_id(workspace_id), document_id),
        )

    def count_workspace(self, workspace_id: str) -> int:
        return self._count(
            "count_workspace",
            "SELECT count(*) FROM knowledge_vectors WHERE workspace_id = %s",
            (require_workspace_id(workspace_id),),
        )

    def count(self) -> int:
        return self._count("count", "SELECT count(*) FROM knowledge_vectors", ())

    def close(self) -> None:
        with self._lock:
            self._discard()
