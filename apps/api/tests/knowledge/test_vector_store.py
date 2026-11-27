"""ChromaVectorStore against a real, local, persistent ChromaDB in ``tmp_path``.

No network: vectors come from ``HashingEmbeddings`` and the collection has no embedding
function. Stores are closed after each test so Windows can delete the temp directory.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from chromadb.api.shared_system_client import SharedSystemClient

from app.knowledge.types import VectorRecord, VectorStoreError
from app.knowledge.vector_store import ChromaVectorStore
from tests.knowledge.fakes import HashingEmbeddings

EMBEDDER = HashingEmbeddings(dimension=64)
COLLECTION = "test_chunks"
WS = "ws-a"
OTHER_WS = "ws-b"


def record(document_id: str, index: int, text: str) -> VectorRecord:
    chunk_id = f"{document_id}-chunk-{index}"
    return VectorRecord(
        vector_id=chunk_id,
        workspace_id=WS,
        document_id=document_id,
        chunk_id=chunk_id,
        embedding=EMBEDDER.embed_query(text),
        metadata={"chunk_index": index, "page_number": index + 1, "is_test": True},
    )


@pytest.fixture
def make_store(tmp_path: Path) -> Iterator[Callable[[], ChromaVectorStore]]:
    stores: list[ChromaVectorStore] = []

    def factory() -> ChromaVectorStore:
        store = ChromaVectorStore(tmp_path / "chroma", COLLECTION)
        stores.append(store)
        return store

    yield factory
    for store in stores:
        store.close()
    SharedSystemClient.clear_system_cache()


@pytest.fixture
def store(make_store: Callable[[], ChromaVectorStore]) -> ChromaVectorStore:
    return make_store()


DOCS = {
    "doc-a": ["password reset steps for user accounts", "configure single sign on provider"],
    "doc-b": ["quarterly revenue report finance", "password policy rotation rules"],
    "doc-c": ["kubernetes deployment rollout strategy"],
}


def seed(store: ChromaVectorStore) -> None:
    store.upsert(
        [record(doc, i, text) for doc, texts in DOCS.items() for i, text in enumerate(texts)]
    )


def test_empty_collection_query_and_counts(store: ChromaVectorStore) -> None:
    assert store.count() == 0
    assert store.count_document(WS, "doc-a") == 0
    assert store.query(WS, EMBEDDER.embed_query("anything"), top_k=5) == []
    assert store.query(WS, EMBEDDER.embed_query("anything"), top_k=5, document_ids=["x"]) == []


def test_upsert_is_idempotent(store: ChromaVectorStore) -> None:
    seed(store)
    assert store.count() == 5
    seed(store)
    assert store.count() == 5
    assert store.count_document(WS, "doc-a") == 2
    store.upsert([])
    assert store.count() == 5


def test_query_orders_by_similarity_and_returns_metadata(store: ChromaVectorStore) -> None:
    seed(store)
    hits = store.query(WS, EMBEDDER.embed_query("password reset user accounts"), top_k=3)

    assert len(hits) == 3
    assert hits[0].vector_id == "doc-a-chunk-0"
    assert hits[0].similarity == pytest.approx(
        sum(
            a * b
            for a, b in zip(
                EMBEDDER.embed_query("password reset user accounts"),
                EMBEDDER.embed_query(DOCS["doc-a"][0]),
                strict=True,
            )
        ),
        abs=1e-4,
    )
    sims = [h.similarity for h in hits]
    assert sims == sorted(sims, reverse=True)
    assert all(-1.0 - 1e-6 <= s <= 1.0 + 1e-6 for s in sims)
    top = hits[0]
    assert top.document_id == "doc-a"
    assert top.chunk_id == "doc-a-chunk-0"
    assert top.metadata["chunk_index"] == 0
    assert top.metadata["is_test"] is True


def test_query_document_filters(store: ChromaVectorStore) -> None:
    seed(store)
    query = EMBEDDER.embed_query("password")

    single = store.query(WS, query, top_k=10, document_ids=["doc-b"])
    assert {h.document_id for h in single} == {"doc-b"}
    assert len(single) == 2

    many = store.query(WS, query, top_k=10, document_ids=["doc-a", "doc-c"])
    assert {h.document_id for h in many} == {"doc-a", "doc-c"}
    assert len(many) == 3

    assert store.query(WS, query, top_k=10, document_ids=[]) == []
    assert store.query(WS, query, top_k=0) == []
    assert len(store.query(WS, query, top_k=100)) == 5


def test_delete_document_removes_only_that_document(store: ChromaVectorStore) -> None:
    seed(store)
    store.delete_document(WS, "doc-a")
    assert store.count_document(WS, "doc-a") == 0
    assert store.count_document(WS, "doc-b") == 2
    assert store.count() == 3
    store.delete_document(WS, "doc-a")  # idempotent
    store.delete_document(WS, "never-existed")
    assert store.count() == 3


def test_persistence_across_instances(make_store: Callable[[], ChromaVectorStore]) -> None:
    first = make_store()
    first.ensure_compatible(EMBEDDER.model_id, EMBEDDER.dimension)
    seed(first)
    first.close()
    SharedSystemClient.clear_system_cache()

    second = make_store()
    assert second.count() == 5
    second.ensure_compatible(EMBEDDER.model_id, EMBEDDER.dimension)
    hits = second.query(WS, EMBEDDER.embed_query("kubernetes rollout"), top_k=1)
    assert hits[0].document_id == "doc-c"


def test_ensure_compatible_records_and_detects_mismatch(
    make_store: Callable[[], ChromaVectorStore],
) -> None:
    store = make_store()
    store.ensure_compatible("model-a", 64)
    store.ensure_compatible("model-a", 64)  # same model: fine

    with pytest.raises(VectorStoreError) as excinfo:
        store.ensure_compatible("model-b", 64)
    assert excinfo.value.code == "embedding_model_mismatch"
    with pytest.raises(VectorStoreError):
        store.ensure_compatible("model-a", 128)

    store.close()
    SharedSystemClient.clear_system_cache()
    reopened = make_store()
    with pytest.raises(VectorStoreError) as excinfo:
        reopened.ensure_compatible("model-b", 64)
    assert excinfo.value.code == "embedding_model_mismatch"


def test_dimension_mismatch_maps_to_store_error(store: ChromaVectorStore) -> None:
    seed(store)
    with pytest.raises(VectorStoreError) as excinfo:
        store.query(WS, [1.0, 0.0, 0.0], top_k=3)
    assert excinfo.value.code == "vector_store_error"


def test_metadata_drops_unsupported_values(store: ChromaVectorStore) -> None:
    rec = VectorRecord(
        vector_id="v1",
        workspace_id=WS,
        document_id="doc-x",
        chunk_id="c1",
        embedding=EMBEDDER.embed_query("hello world"),
        metadata={"section": "Intro", "score": 0.5, "bad": None},  # type: ignore[dict-item]
    )
    store.upsert([rec])
    hit = store.query(WS, EMBEDDER.embed_query("hello world"), top_k=1)[0]
    assert hit.metadata == {
        "section": "Intro",
        "score": 0.5,
        "workspace_id": WS,
        "document_id": "doc-x",
        "chunk_id": "c1",
    }


def test_unavailable_store_maps_error_without_leaking_path(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    store = ChromaVectorStore(blocker / "chroma", COLLECTION)
    with pytest.raises(VectorStoreError) as excinfo:
        store.count()
    assert excinfo.value.code == "vector_store_unavailable"
    assert str(tmp_path) not in excinfo.value.message
    store.close()


def test_workspace_scope_isolates_query_count_and_delete(store: ChromaVectorStore) -> None:
    """Real Chroma: identical document ids in two workspaces never see each other."""
    store.ensure_compatible(EMBEDDER.model_id, EMBEDDER.dimension)
    text = "password reset steps for user accounts"
    mine = record("shared-doc", 0, text)
    theirs = VectorRecord(
        vector_id="other-ws-vector",
        workspace_id=OTHER_WS,
        document_id="shared-doc",
        chunk_id="other-ws-vector",
        embedding=EMBEDDER.embed_query(text),
        metadata={},
    )
    store.upsert([mine, theirs])

    hits = store.query(WS, EMBEDDER.embed_query(text), top_k=10)
    assert [h.vector_id for h in hits] == [mine.vector_id]
    assert all(h.metadata["workspace_id"] == WS for h in hits)
    filtered = store.query(OTHER_WS, EMBEDDER.embed_query(text), 10, ["shared-doc"])
    assert [h.vector_id for h in filtered] == ["other-ws-vector"]
    assert store.count_document(WS, "shared-doc") == 1
    assert store.count_workspace(OTHER_WS) == 1

    store.delete_document(WS, "shared-doc")
    assert store.count_document(WS, "shared-doc") == 0
    assert store.count_document(OTHER_WS, "shared-doc") == 1


@pytest.mark.parametrize("scope", ["", "   "])
def test_empty_workspace_scope_is_refused(store: ChromaVectorStore, scope: str) -> None:
    with pytest.raises(ValueError, match="workspace_id"):
        store.query(scope, EMBEDDER.embed_query("x"), top_k=1)
    with pytest.raises(ValueError, match="workspace_id"):
        store.delete_document(scope, "doc")
    with pytest.raises(ValueError, match="workspace_id"):
        store.count_workspace(scope)
