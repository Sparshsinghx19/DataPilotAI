"""Tests for Dataset API endpoints and ingestion service."""

from collections.abc import AsyncIterator
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.api.deps import get_db_session
from app.db.base import Base
from app.db.postgres import create_session_factory
from app.main import create_app
from tests.conftest import make_settings

SAMPLE_CSV_CONTENT = b"""transaction_id,customer_id,amount,category
tx_001,cust_101,150.50,electronics
tx_002,cust_102,25.00,groceries
tx_003,cust_101,75.20,electronics
tx_004,,12.00,groceries
"""


@pytest.fixture
def test_app_and_client() -> tuple[TestClient, AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    import asyncio

    async def _init_db() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_db())

    factory = create_session_factory(engine)

    async def _override_get_db_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app(make_settings())
    app.dependency_overrides[get_db_session] = _override_get_db_session

    client = TestClient(app)
    return client, engine


def test_upload_valid_csv(test_app_and_client: tuple[TestClient, AsyncEngine]) -> None:
    client, _ = test_app_and_client

    response = client.post(
        "/api/v1/datasets",
        files={"file": ("transactions.csv", BytesIO(SAMPLE_CSV_CONTENT), "text/csv")},
        data={"name": "Retail Transactions"},
    )

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Retail Transactions"
    assert data["original_filename"] == "transactions.csv"
    assert data["row_count"] == 4
    assert data["column_count"] == 4
    assert "id" in data
    assert "storage_key" not in data  # Ensure internal storage key is not exposed!


def test_upload_rejects_non_csv(test_app_and_client: tuple[TestClient, AsyncEngine]) -> None:
    client, _ = test_app_and_client

    response = client.post(
        "/api/v1/datasets",
        files={"file": ("document.txt", BytesIO(b"hello world"), "text/plain")},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_file_type"


def test_upload_rejects_empty_file(test_app_and_client: tuple[TestClient, AsyncEngine]) -> None:
    client, _ = test_app_and_client

    response = client.post(
        "/api/v1/datasets",
        files={"file": ("empty.csv", BytesIO(b""), "text/csv")},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_file"


def test_list_datasets_and_retrieval(test_app_and_client: tuple[TestClient, AsyncEngine]) -> None:
    client, _ = test_app_and_client

    # Upload first
    create_resp = client.post(
        "/api/v1/datasets",
        files={"file": ("sales.csv", BytesIO(SAMPLE_CSV_CONTENT), "text/csv")},
        data={"name": "Q1 Sales"},
    )
    dataset_id = create_resp.json()["id"]

    # List datasets
    list_resp = client.get("/api/v1/datasets?limit=10&offset=0")
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data["total"] >= 1
    assert any(item["id"] == dataset_id for item in list_data["items"])

    # Get single dataset
    get_resp = client.get(f"/api/v1/datasets/{dataset_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["name"] == "Q1 Sales"

    # Get schema
    schema_resp = client.get(f"/api/v1/datasets/{dataset_id}/schema")
    assert schema_resp.status_code == 200
    schema_data = schema_resp.json()
    assert schema_data["total_columns"] == 4
    col_names = [c["name"] for c in schema_data["columns"]]
    assert "transaction_id" in col_names
    assert "amount" in col_names

    # Get quality
    quality_resp = client.get(f"/api/v1/datasets/{dataset_id}/quality")
    assert quality_resp.status_code == 200
    quality_data = quality_resp.json()
    assert quality_data["row_count"] == 4
    assert quality_data["duplicate_row_count"] == 0
    assert quality_data["null_percentages"]["customer_id"] == 25.0

    # Get preview
    preview_resp = client.get(f"/api/v1/datasets/{dataset_id}/preview?limit=10")
    assert preview_resp.status_code == 200
    preview_data = preview_resp.json()
    assert len(preview_data["rows"]) == 4
    assert preview_data["columns"] == ["transaction_id", "customer_id", "amount", "category"]
    # Check null customer_id is None
    assert preview_data["rows"][3]["customer_id"] is None


def test_get_dataset_not_found(test_app_and_client: tuple[TestClient, AsyncEngine]) -> None:
    client, _ = test_app_and_client
    random_id = str(uuid4())

    response = client.get(f"/api/v1/datasets/{random_id}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "dataset_not_found"


def test_file_persisted_to_disk_and_checksum_verified_original_1(
    test_app_and_client: tuple[TestClient, AsyncEngine],
) -> None:
    import hashlib

    from app.services.dataset import resolve_storage_path

    client, _ = test_app_and_client
    test_content = b"col1,col2\n100,abc\n200,def\n"
    expected_hash = hashlib.sha256(test_content).hexdigest()

    resp = client.post(
        "/api/v1/datasets",
        files={"file": ("verified_data.csv", BytesIO(test_content), "text/csv")},
        data={"name": "Disk Verified Dataset"},
    )
    assert resp.status_code == 201
    dataset_id = resp.json()["id"]

    # Verify storage path exists and matches content
    storage_path = resolve_storage_path(f"datasets/{dataset_id}/verified_data.csv")
    assert storage_path.is_file()
    assert storage_path.read_bytes() == test_content
    assert resp.json()["checksum_sha256"] == expected_hash

    # Clean up test file
    storage_path.unlink(missing_ok=True)


def test_path_traversal_rejected_original_1() -> None:
    from app.core.errors import AppError
    from app.services.dataset import resolve_storage_path

    with pytest.raises(AppError) as exc_info:
        resolve_storage_path("../../../etc/passwd")
    assert exc_info.value.code == "path_traversal"
    assert exc_info.value.status_code == 400


def test_schema_profiling_rich_types_original_1(
    test_app_and_client: tuple[TestClient, AsyncEngine],
) -> None:
    client, _ = test_app_and_client
    rich_csv = b"""id,score,active,event_time,note
1,95.5,true,2026-01-01 12:00:00,first note
2,88.0,false,2026-01-02 14:30:00,
3,,true,2026-01-03 09:15:00,third note
"""
    resp = client.post(
        "/api/v1/datasets",
        files={"file": ("rich.csv", BytesIO(rich_csv), "text/csv")},
    )
    assert resp.status_code == 201
    dataset_id = resp.json()["id"]

    schema_resp = client.get(f"/api/v1/datasets/{dataset_id}/schema")
    assert schema_resp.status_code == 200
    columns = {c["name"]: c for c in schema_resp.json()["columns"]}

    assert columns["id"]["inferred_type"] == "integer"
    assert columns["id"]["nullable"] is False
    assert columns["score"]["inferred_type"] == "float"
    assert columns["score"]["nullable"] is True
    assert columns["active"]["inferred_type"] == "boolean"
    assert columns["note"]["inferred_type"] == "string"
    assert columns["note"]["nullable"] is True

    quality_resp = client.get(f"/api/v1/datasets/{dataset_id}/quality")
    assert quality_resp.status_code == 200
    quality = quality_resp.json()
    assert quality["row_count"] == 3
    assert quality["null_percentages"]["score"] == 33.33
    assert quality["null_percentages"]["note"] == 33.33
    assert quality["null_percentages"]["id"] == 0.0


def test_file_persisted_to_disk_and_checksum_verified(
    test_app_and_client: tuple[TestClient, AsyncEngine],
) -> None:
    import hashlib

    from app.services.dataset import resolve_storage_path

    client, _ = test_app_and_client
    test_content = b"col1,col2\n100,abc\n200,def\n"
    expected_hash = hashlib.sha256(test_content).hexdigest()

    resp = client.post(
        "/api/v1/datasets",
        files={"file": ("verified_data.csv", BytesIO(test_content), "text/csv")},
        data={"name": "Disk Verified Dataset"},
    )
    assert resp.status_code == 201
    dataset_id = resp.json()["id"]

    # Verify storage path exists and matches content
    storage_path = resolve_storage_path(f"datasets/{dataset_id}/verified_data.csv")
    assert storage_path.is_file()
    assert storage_path.read_bytes() == test_content
    assert resp.json()["checksum_sha256"] == expected_hash

    # Clean up test file
    storage_path.unlink(missing_ok=True)


def test_path_traversal_rejected() -> None:
    from app.core.errors import AppError
    from app.services.dataset import resolve_storage_path

    with pytest.raises(AppError) as exc_info:
        resolve_storage_path("../../../etc/passwd")
    assert exc_info.value.code == "path_traversal"
    assert exc_info.value.status_code == 400


def test_schema_profiling_rich_types(
    test_app_and_client: tuple[TestClient, AsyncEngine],
) -> None:
    client, _ = test_app_and_client
    rich_csv = b"""id,score,active,event_time,note
1,95.5,true,2026-01-01 12:00:00,first note
2,88.0,false,2026-01-02 14:30:00,
3,,true,2026-01-03 09:15:00,third note
"""
    resp = client.post(
        "/api/v1/datasets",
        files={"file": ("rich.csv", BytesIO(rich_csv), "text/csv")},
    )
    assert resp.status_code == 201
    dataset_id = resp.json()["id"]

    schema_resp = client.get(f"/api/v1/datasets/{dataset_id}/schema")
    assert schema_resp.status_code == 200
    columns = {c["name"]: c for c in schema_resp.json()["columns"]}

    assert columns["id"]["inferred_type"] == "integer"
    assert columns["id"]["nullable"] is False
    assert columns["score"]["inferred_type"] == "float"
    assert columns["score"]["nullable"] is True
    assert columns["active"]["inferred_type"] == "boolean"
    assert columns["note"]["inferred_type"] == "string"
    assert columns["note"]["nullable"] is True

    quality_resp = client.get(f"/api/v1/datasets/{dataset_id}/quality")
    assert quality_resp.status_code == 200
    quality = quality_resp.json()
    assert quality["row_count"] == 3
    assert quality["null_percentages"]["score"] == 33.33
    assert quality["null_percentages"]["note"] == 33.33
    assert quality["null_percentages"]["id"] == 0.0
