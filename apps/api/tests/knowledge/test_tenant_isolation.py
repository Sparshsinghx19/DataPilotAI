"""Cross-tenant negative matrix (saas-architecture.md §11 P0.10).

Two independent users, each with a personal workspace, exercise every tenant endpoint against
the other's resources by known UUID. Expected: 404 (never 403), empty lists, no retrieval or
citation of foreign chunks, no foreign vector mutations, no cross-tenant dedupe oracle.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from app.models.knowledge import DocumentChunk, KnowledgeMessage
from tests.auth_helpers import DEFAULT_EMAIL
from tests.knowledge.conftest import Harness

API = "/api/v1"
BOB = "bob@example.com"

ALICE_DOC = b"""# Alice Treasury Runbook

Wire transfers above the treasury threshold require dual approval by the finance controller.
The reconciliation ledger for vendor payouts is closed every Friday at noon.
"""
BOB_DOC = b"""# Bob Marketing Notes

Campaign landing pages must load in under two seconds on mobile networks.
"""
ALICE_QUESTION = "What approval do wire transfers above the treasury threshold require?"
CSV = b"id,amount\n1,10.5\n2,20.0\n"


def _alice_setup(h: Harness) -> dict[str, Any]:
    h.as_user(DEFAULT_EMAIL)
    doc = h.upload("treasury.md", ALICE_DOC).json()
    assert doc["status"] == "indexed"
    conv = h.client.post(f"{API}/knowledge/conversations", json={"title": "Alice"}).json()
    h.llm.queue("Dual approval by the finance controller is required [S1].")
    answer = h.client.post(
        f"{API}/knowledge/query", json={"question": ALICE_QUESTION, "conversation_id": conv["id"]}
    ).json()
    assert answer["status"] == "answered"
    assert answer["citations"], answer
    dataset = h.client.post(
        f"{API}/datasets", files={"file": ("ledger.csv", CSV, "text/csv")}
    ).json()
    return {"doc": doc, "conv": conv, "answer": answer, "dataset": dataset}


def test_two_users_get_separate_personal_workspaces(harness: Harness) -> None:
    alice = harness.as_user(DEFAULT_EMAIL)
    bob = harness.as_user(BOB)
    assert alice["default_workspace_id"] != bob["default_workspace_id"]
    assert [w["id"] for w in bob["workspaces"]] == [bob["default_workspace_id"]]


def test_cross_tenant_matrix_returns_404_for_known_ids(harness: Harness) -> None:
    a = _alice_setup(harness)
    doc_id, conv_id, ds_id = a["doc"]["id"], a["conv"]["id"], a["dataset"]["id"]
    alice_ws = harness.identities[DEFAULT_EMAIL]["default_workspace_id"]
    vectors_before = harness.vectors.count_document(alice_ws, doc_id)
    assert vectors_before > 0

    harness.as_user(BOB)
    matrix = [
        ("GET", f"/documents/{doc_id}", "document_not_found"),
        ("DELETE", f"/documents/{doc_id}", "document_not_found"),
        ("POST", f"/documents/{doc_id}/reindex", "document_not_found"),
        ("GET", f"/knowledge/conversations/{conv_id}", "conversation_not_found"),
        ("GET", f"/knowledge/conversations/{conv_id}/messages", "conversation_not_found"),
        ("DELETE", f"/knowledge/conversations/{conv_id}", "conversation_not_found"),
        ("GET", f"/datasets/{ds_id}", "dataset_not_found"),
        ("GET", f"/datasets/{ds_id}/schema", "dataset_not_found"),
        ("GET", f"/datasets/{ds_id}/quality", "dataset_not_found"),
        ("GET", f"/datasets/{ds_id}/preview", "dataset_not_found"),
    ]
    for method, path, code in matrix:
        response = harness.client.request(method, f"{API}{path}")
        assert response.status_code == 404, (method, path, response.text)
        assert response.json()["error"]["code"] == code
        # Nothing about the foreign resource leaks into the error body.
        assert "treasury" not in response.text.lower()

    # Asking inside Alice's conversation is impossible.
    query = harness.client.post(
        f"{API}/knowledge/query", json={"question": ALICE_QUESTION, "conversation_id": conv_id}
    )
    assert query.status_code == 404
    assert query.json()["error"]["code"] == "conversation_not_found"

    # Workspace header pointing at Alice's workspace is rejected (membership check).
    hijack = harness.client.get(f"{API}/documents", headers={"X-Workspace-Id": alice_ws})
    assert hijack.status_code == 404
    assert hijack.json()["error"]["code"] == "workspace_not_found"

    # Lists and counters are empty for Bob.
    assert harness.client.get(f"{API}/documents").json()["total"] == 0
    assert harness.client.get(f"{API}/knowledge/conversations").json()["total"] == 0
    assert harness.client.get(f"{API}/datasets").json()["total"] == 0
    status = harness.client.get(f"{API}/knowledge/status").json()
    assert status["documents"]["total"] == 0
    assert status["documents"]["chunks"] == 0
    assert status["vector_store"]["vector_count"] == 0

    # Bob's attempted DELETE / reindex mutated nothing of Alice's.
    assert harness.vectors.count_document(alice_ws, doc_id) == vectors_before
    harness.as_user(DEFAULT_EMAIL)
    assert harness.client.get(f"{API}/documents/{doc_id}").json()["status"] == "indexed"
    messages = harness.client.get(f"{API}/knowledge/conversations/{conv_id}/messages").json()
    assert messages["total"] == 2
    assert harness.client.get(f"{API}/datasets/{ds_id}/preview").status_code == 200


def test_rag_retrieval_and_citations_never_cross_workspaces(harness: Harness) -> None:
    a = _alice_setup(harness)
    alice_doc = a["doc"]["id"]
    alice_chunk_ids = {c["chunk_id"] for c in a["answer"]["sources"]}

    harness.as_user(BOB)
    bob_doc = harness.upload("marketing.md", BOB_DOC).json()
    requests_before = len(harness.llm.requests)

    # Same question Alice asked: Bob's workspace holds nothing relevant.
    response = harness.client.post(f"{API}/knowledge/query", json={"question": ALICE_QUESTION})
    assert response.status_code == 200
    body = response.json()
    returned = {s["chunk_id"] for s in body["sources"]} | {c["chunk_id"] for c in body["citations"]}
    assert not returned & alice_chunk_ids
    assert all(s["document_id"] == bob_doc["id"] for s in body["sources"])
    assert "treasury" not in response.text.lower()
    # If the LLM was called, its prompt held only Bob's content.
    for request in harness.llm.requests[requests_before:]:
        prompt = " ".join(m.content for m in request.messages).lower()
        assert "treasury" not in prompt
        assert "finance controller" not in prompt

    # Explicitly filtering on Alice's document id yields nothing.
    filtered = harness.client.post(
        f"{API}/knowledge/query",
        json={"question": ALICE_QUESTION, "document_ids": [alice_doc]},
    ).json()
    assert filtered["sources"] == []
    assert filtered["citations"] == []
    assert filtered["status"] == "insufficient_context"


def test_identical_upload_in_another_workspace_is_not_a_duplicate(harness: Harness) -> None:
    harness.as_user(DEFAULT_EMAIL)
    first = harness.upload("same.md", ALICE_DOC)
    assert first.status_code == 202
    again = harness.upload("same.md", ALICE_DOC)
    assert again.status_code == 409  # same workspace: dedupe still applies
    assert again.json()["error"]["code"] == "document_duplicate"

    harness.as_user(BOB)
    second = harness.upload("same.md", ALICE_DOC)
    assert second.status_code == 202, second.text  # no cross-tenant 409 oracle
    assert second.json()["id"] != first.json()["id"]
    assert second.json()["status"] == "indexed"


def test_vector_deletion_and_reindex_are_workspace_scoped(harness: Harness) -> None:
    harness.as_user(DEFAULT_EMAIL)
    alice_ws = harness.identities[DEFAULT_EMAIL]["default_workspace_id"]
    alice_doc = harness.upload("same.md", ALICE_DOC).json()
    harness.as_user(BOB)
    bob_ws = harness.identities[BOB]["default_workspace_id"]
    bob_doc = harness.upload("same.md", ALICE_DOC).json()  # identical content
    a_count = harness.vectors.count_document(alice_ws, alice_doc["id"])
    b_count = harness.vectors.count_document(bob_ws, bob_doc["id"])
    assert a_count == b_count > 0
    assert harness.vectors.count_workspace(alice_ws) == a_count
    assert harness.vectors.count_workspace(bob_ws) == b_count

    # Bob re-indexes and deletes his copy; Alice's vectors and chunks are untouched.
    assert harness.client.post(f"{API}/documents/{bob_doc['id']}/reindex").status_code == 202
    assert harness.vectors.count_document(alice_ws, alice_doc["id"]) == a_count
    assert harness.vectors.count_document(bob_ws, bob_doc["id"]) == b_count
    assert harness.client.delete(f"{API}/documents/{bob_doc['id']}").status_code == 204
    assert harness.vectors.count_workspace(bob_ws) == 0
    assert harness.vectors.count_document(alice_ws, alice_doc["id"]) == a_count
    assert harness.vectors.document_vector_count(bob_doc["id"]) == 0

    async def chunk_counts() -> dict[str, int]:
        async with harness.engine.connect() as conn:
            rows = await conn.execute(
                select(DocumentChunk.workspace_id, func.count()).group_by(
                    DocumentChunk.workspace_id
                )
            )
            return {str(ws): int(n) for ws, n in rows.all()}

    assert harness.run(chunk_counts()) == {alice_ws: a_count}

    # Alice can still retrieve from her own copy.
    harness.as_user(DEFAULT_EMAIL)
    harness.llm.queue("Dual approval is required [S1].")
    answer = harness.client.post(f"{API}/knowledge/query", json={"question": ALICE_QUESTION})
    assert answer.json()["status"] == "answered"
    assert {s["document_id"] for s in answer.json()["sources"]} == {alice_doc["id"]}


def test_stale_vector_in_wrong_workspace_is_discarded_by_postgres_revalidation(
    harness: Harness,
) -> None:
    """A vector mislabelled with Bob's workspace (e.g. a corrupted index) must still never
    surface Alice's chunk: PostgreSQL re-validation checks the chunk's own workspace."""
    harness.as_user(DEFAULT_EMAIL)
    harness.upload("treasury.md", ALICE_DOC)
    harness.as_user(BOB)
    bob_ws = harness.identities[BOB]["default_workspace_id"]
    for key, record in list(harness.vectors.records.items()):
        harness.vectors.records[key] = type(record)(
            vector_id=record.vector_id,
            workspace_id=bob_ws,  # forged scope
            document_id=record.document_id,
            chunk_id=record.chunk_id,
            embedding=record.embedding,
            metadata=record.metadata,
        )
    response = harness.client.post(f"{API}/knowledge/query", json={"question": ALICE_QUESTION})
    body = response.json()
    assert body["sources"] == []
    assert body["status"] == "insufficient_context"
    assert "treasury" not in response.text.lower()


def test_messages_carry_their_conversation_workspace(harness: Harness) -> None:
    a = _alice_setup(harness)
    alice_ws = UUID(harness.identities[DEFAULT_EMAIL]["default_workspace_id"])

    async def message_workspaces() -> set[UUID]:
        async with harness.engine.connect() as conn:
            rows = await conn.execute(
                select(KnowledgeMessage.workspace_id).where(
                    KnowledgeMessage.conversation_id == UUID(a["conv"]["id"])
                )
            )
            return {row[0] for row in rows.all()}

    assert harness.run(message_workspaces()) == {alice_ws}
