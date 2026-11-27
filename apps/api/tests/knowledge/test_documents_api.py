"""Document lifecycle through the real API: upload → extract → chunk → embed → index,
plus duplicates, validation, deletion, re-indexing and failure compensation."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select

from app.models.knowledge import DocumentChunk, KnowledgeDocument
from tests.knowledge.conftest import Harness, build_harness
from tests.knowledge.test_extraction import build_pdf

STANDARDS_MD = b"""# Data Engineering Standards

These standards apply to every production pipeline.

## Validation

Validate transaction amounts are positive before loading.
Reject records with missing customer identifiers.

## Loading

Load cleaned records into PostgreSQL using batched inserts.
"""


async def _chunks(harness: Harness, document_id: UUID) -> list[DocumentChunk]:
    async with harness.runtime.runner.pipeline._sessions() as session:
        return list(
            await session.scalars(
                select(DocumentChunk)
                .where(DocumentChunk.document_id == document_id)
                .order_by(DocumentChunk.chunk_index)
            )
        )


def test_markdown_upload_is_indexed_end_to_end(harness: Harness) -> None:
    response = harness.upload("standards.md", STANDARDS_MD)

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "indexed"  # inline ingestion in tests
    assert body["chunk_count"] > 0
    assert body["embedding_model"] == harness.embeddings.model_id
    assert body["content_type"] == "text/markdown"
    assert "storage_key" not in body
    document_id = UUID(body["id"])

    chunks = harness.run(_chunks(harness, document_id))
    assert len(chunks) == body["chunk_count"]
    assert harness.vectors.count_document(harness.workspace_id, str(document_id)) == len(chunks)
    assert {tuple(c.section_path or []) for c in chunks} >= {
        ("Data Engineering Standards", "Validation")
    }
    assert all(c.vector_id == str(c.id) for c in chunks)


def test_pdf_upload_preserves_page_numbers(harness: Harness) -> None:
    pdf = build_pdf([["Page one covers customer validation rules."], ["Page two covers loading."]])

    body = harness.upload("policy.pdf", pdf).json()

    assert body["status"] == "indexed", body
    assert body["page_count"] == 2
    chunks = harness.run(_chunks(harness, UUID(body["id"])))
    assert sorted({c.page_number for c in chunks}) == [1, 2]


def test_duplicate_upload_is_rejected_with_existing_id(harness: Harness) -> None:
    first = harness.upload("standards.md", STANDARDS_MD).json()

    response = harness.upload("copy.md", STANDARDS_MD)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "document_duplicate"
    assert error["details"][0]["message"] == first["id"]
    assert harness.client.get("/api/v1/documents").json()["total"] == 1


def test_state_changing_requests_require_client_header(harness: Harness) -> None:
    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("a.md", b"# A\n\ntext", "text/markdown")},
        headers={"X-DataPilot-Client": "other"},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "client_header_required"


def test_unsupported_and_spoofed_files_are_rejected(harness: Harness) -> None:
    unsupported = harness.upload("data.exe", b"MZ\x90\x00")
    spoofed = harness.upload("fake.pdf", b"this is plain text pretending to be a pdf")

    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "unsupported_file_type"
    assert spoofed.status_code == 400
    assert spoofed.json()["error"]["code"] == "file_type_mismatch"
    # Nothing left behind on disk.
    documents_dir = harness.documents_dir
    assert not documents_dir.exists() or not any(documents_dir.iterdir())


def test_oversized_upload_is_rejected(tmp_path: Path) -> None:
    from tests.conftest import make_settings

    settings = make_settings(storage_dir=tmp_path / "s", document_max_bytes=2048)
    harness_gen = build_harness(settings)  # keep a reference: GC would stop the app
    harness = next(harness_gen)
    try:
        response = harness.upload("big.txt", b"a" * 5000)
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"
        # Just over the document limit but within multipart allowance: service-level check.
        response = harness.upload("big2.txt", b"b" * 2100)
        assert response.status_code == 413
    finally:
        harness_gen.close()


def test_filename_is_sanitised_and_storage_key_is_generated(harness: Harness) -> None:
    body = harness.upload("../../etc/evil name.md", b"# Title\n\nSafe content here.").json()

    assert body["original_filename"] == "evil name.md"
    stored = list((harness.documents_dir).rglob("*"))
    assert all("evil" not in p.name for p in stored)


def test_failed_extraction_is_recorded_and_recoverable(harness: Harness) -> None:
    body = harness.upload("empty.md", b"# Only a heading\n").json()

    assert body["status"] == "failed"
    assert body["error_code"] == "document_empty"
    assert body["error_stage"] == "extracting"
    assert body["error_message"]
    assert body["chunk_count"] == 0

    retry = harness.client.post(f"/api/v1/documents/{body['id']}/reindex")
    assert retry.status_code == 202
    assert retry.json()["status"] == "failed"  # same content, same deterministic failure


def test_vector_store_failure_rolls_back_chunks(harness: Harness) -> None:
    harness.vectors.fail_on_upsert = True

    body = harness.upload("standards.md", STANDARDS_MD).json()

    assert body["status"] == "failed"
    assert body["error_code"] == "vector_store_unavailable"
    assert body["error_stage"] == "indexing"
    assert harness.run(_chunks(harness, UUID(body["id"]))) == []
    assert harness.vectors.count() == 0

    harness.vectors.fail_on_upsert = False
    recovered = harness.client.post(f"/api/v1/documents/{body['id']}/reindex").json()
    assert recovered["status"] == "indexed"


def test_reindex_is_idempotent(harness: Harness) -> None:
    body = harness.upload("standards.md", STANDARDS_MD).json()
    document_id = UUID(body["id"])
    before = [c.id for c in harness.run(_chunks(harness, document_id))]

    response = harness.client.post(f"/api/v1/documents/{document_id}/reindex")

    assert response.status_code == 202
    assert response.json()["status"] == "indexed"
    after = [c.id for c in harness.run(_chunks(harness, document_id))]
    assert after == before  # deterministic ids, no duplicates
    assert harness.vectors.count() == len(before)


def test_delete_removes_rows_vectors_and_file(harness: Harness) -> None:
    body = harness.upload("standards.md", STANDARDS_MD).json()
    document_id = body["id"]
    other = harness.upload("other.md", b"# Other\n\nUnrelated runbook text.").json()

    response = harness.client.delete(f"/api/v1/documents/{document_id}")

    assert response.status_code == 204
    assert harness.client.get(f"/api/v1/documents/{document_id}").status_code == 404
    assert harness.vectors.count_document(harness.workspace_id, document_id) == 0
    assert harness.vectors.count_document(harness.workspace_id, other["id"]) == other["chunk_count"]
    assert harness.run(_chunks(harness, UUID(document_id))) == []
    assert len(list((harness.documents_dir).iterdir())) == 1
    assert harness.client.delete(f"/api/v1/documents/{document_id}").status_code == 404


def test_list_pagination_status_filter_and_uuid_validation(harness: Harness) -> None:
    harness.upload("a.md", b"# A\n\nAlpha content for the list.")
    harness.upload("b.md", b"# B only heading\n")  # fails: empty

    page = harness.client.get("/api/v1/documents", params={"limit": 1}).json()
    failed = harness.client.get("/api/v1/documents", params={"status": "failed"}).json()

    assert page["total"] == 2
    assert len(page["items"]) == 1
    assert failed["total"] == 1
    assert failed["items"][0]["error_code"] == "document_empty"
    assert harness.client.get("/api/v1/documents/not-a-uuid").status_code == 422
    assert harness.client.get("/api/v1/documents", params={"limit": 1000}).status_code == 422


def test_document_counts_survive_in_database(harness: Harness) -> None:
    harness.upload("standards.md", STANDARDS_MD)

    async def _count() -> int:
        async with harness.runtime.runner.pipeline._sessions() as session:
            return int(
                await session.scalar(select(func.count()).select_from(KnowledgeDocument)) or 0
            )

    assert harness.run(_count()) == 1
