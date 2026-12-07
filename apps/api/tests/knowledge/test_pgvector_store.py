"""PgVectorStore against a real PostgreSQL with the vector extension (integration).

Run against a migrated database, e.g. the pgvector image:
    DATAPILOT_INTEGRATION=1 DATAPILOT_PGVECTOR_TEST=1 \
        uv run pytest tests/knowledge/test_pgvector_store.py
(POSTGRES_* settings point at that database). Rows are created in fresh workspaces and removed.
"""

from __future__ import annotations

import math
import os
import uuid

import pytest

from app.core.config import get_settings
from app.db.postgres import sync_conninfo
from app.knowledge.pgvector_store import PgVectorStore
from app.knowledge.types import VectorRecord, VectorStoreError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("DATAPILOT_PGVECTOR_TEST") != "1",
        reason="set DATAPILOT_PGVECTOR_TEST=1 with a pgvector database",
    ),
]


def _unit(*values: float) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


@pytest.fixture
def store_and_workspaces():
    import psycopg

    settings = get_settings()
    info = sync_conninfo(settings)
    workspaces = [uuid.uuid4(), uuid.uuid4()]
    with psycopg.connect(**info, autocommit=True) as conn:
        for ws in workspaces:
            conn.execute(
                "INSERT INTO workspaces (id, name, slug, is_personal, created_at) "
                "VALUES (%s, 'pgv test', %s, false, now())",
                (ws, f"pgv-{ws.hex[:12]}"),
            )
        conn.execute("DELETE FROM knowledge_vector_settings")
    store = PgVectorStore(lambda: info, connect_timeout=5)
    yield store, [str(ws) for ws in workspaces]
    store.close()
    with psycopg.connect(**info, autocommit=True) as conn:
        for ws in workspaces:
            conn.execute("DELETE FROM workspaces WHERE id = %s", (ws,))
        conn.execute("DELETE FROM knowledge_vector_settings")


def _record(ws: str, doc: str, chunk: str, vector: list[float]) -> VectorRecord:
    return VectorRecord(
        vector_id=f"{ws[:8]}-{chunk}",
        workspace_id=ws,
        document_id=doc,
        chunk_id=chunk,
        embedding=vector,
        metadata={"heading": "h", "page": 1},
    )


def test_scoped_search_filters_counts_and_cascade(store_and_workspaces) -> None:
    store, (ws_a, ws_b) = store_and_workspaces
    store.ensure_compatible("model-x", 3)
    store.ensure_compatible("model-x", 3)  # idempotent
    with pytest.raises(VectorStoreError) as mismatch:
        store.ensure_compatible("model-y", 3)
    assert mismatch.value.code == "embedding_model_mismatch"

    store.upsert(
        [
            _record(ws_a, "d1", "c1", _unit(1, 0, 0)),
            _record(ws_a, "d2", "c2", _unit(0, 1, 0)),
            _record(ws_b, "d1", "c3", _unit(1, 0, 0)),  # same doc id, other tenant
        ]
    )
    hits = store.query(ws_a, _unit(1, 0.1, 0), top_k=5)
    assert [h.chunk_id for h in hits] == ["c1", "c2"]  # never ws_b's chunk
    assert hits[0].similarity == pytest.approx(0.995, abs=1e-3)
    assert hits[0].metadata["workspace_id"] == ws_a
    assert [h.chunk_id for h in store.query(ws_a, _unit(1, 0, 0), 5, ["d2"])] == ["c2"]
    assert store.query(ws_a, _unit(1, 0, 0), 5, []) == []
    assert store.count_workspace(ws_a) == 2
    assert store.count_document(ws_b, "d1") == 1

    # Upsert replaces; delete is tenant-scoped.
    store.upsert([_record(ws_a, "d1", "c1", _unit(0, 0, 1))])
    assert store.query(ws_a, _unit(0, 0, 1), 1)[0].chunk_id == "c1"
    store.delete_document(ws_a, "d1")
    assert store.count_document(ws_a, "d1") == 0
    assert store.count_document(ws_b, "d1") == 1

    # Deleting a workspace removes its vectors (ON DELETE CASCADE).
    import psycopg

    with psycopg.connect(**sync_conninfo(get_settings()), autocommit=True) as conn:
        conn.execute("DELETE FROM workspaces WHERE id = %s", (uuid.UUID(ws_b),))
    assert store.count_workspace(ws_b) == 0
