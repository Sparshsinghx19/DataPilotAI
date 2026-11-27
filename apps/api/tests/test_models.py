"""Tests for database ORM models and metadata."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.base import Base
from app.db.postgres import create_session_factory
from app.models.dataset import Dataset


def test_dataset_model_instantiation() -> None:
    now = datetime.now(UTC)
    dataset = Dataset(
        name="Customer Transactions",
        original_filename="transactions_2026.csv",
        storage_key="datasets/trans_2026.csv",
        file_size_bytes=1024 * 50,
        checksum_sha256="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )

    assert isinstance(dataset.id, UUID)
    assert dataset.name == "Customer Transactions"
    assert dataset.original_filename == "transactions_2026.csv"
    assert dataset.storage_key == "datasets/trans_2026.csv"
    assert dataset.file_extension == "csv"
    assert dataset.content_type == "text/csv"
    assert dataset.file_size_bytes == 51200
    assert dataset.row_count is None
    assert dataset.column_count is None
    assert dataset.schema_metadata is None
    assert dataset.quality_metadata is None
    assert dataset.created_at.tzinfo is not None
    assert dataset.updated_at.tzinfo is not None
    assert dataset.created_at >= now
    assert repr(dataset) == (
        f"<Dataset id={dataset.id} name='Customer Transactions' "
        f"storage_key='datasets/trans_2026.csv'>"
    )


def test_dataset_metadata_json_serialization() -> None:
    schema_meta = {
        "columns": [
            {"name": "tx_id", "type": "string", "nullable": False},
            {"name": "amount", "type": "decimal", "nullable": True},
        ]
    }
    quality_meta = {
        "row_count": 1000,
        "null_percentages": {"tx_id": 0.0, "amount": 0.05},
        "duplicate_rows": 0,
    }

    dataset = Dataset(
        name="Orders",
        original_filename="orders.csv",
        storage_key="datasets/orders.csv",
        file_size_bytes=4096,
        checksum_sha256="abc1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef",
        row_count=1000,
        column_count=2,
        schema_metadata=schema_meta,
        quality_metadata=quality_meta,
    )

    assert dataset.schema_metadata == schema_meta
    assert dataset.quality_metadata == quality_meta
    assert dataset.schema_metadata["columns"][0]["name"] == "tx_id"  # type: ignore[index]


def test_dataset_persistence_roundtrip() -> None:
    async def _test() -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        factory = create_session_factory(engine)
        dataset_id = uuid4()
        dataset = Dataset(
            id=dataset_id,
            name="Product Catalog",
            original_filename="catalog.csv",
            storage_key="datasets/catalog_v1.csv",
            workspace_id=uuid4(),
            file_size_bytes=2048,
            checksum_sha256="1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef",
            row_count=150,
            column_count=5,
            schema_metadata={"columns": [{"name": "sku", "type": "string"}]},
            quality_metadata={"null_count": 0},
        )

        async with factory() as session:
            session.add(dataset)
            await session.commit()

        async with factory() as session:
            stmt = select(Dataset).where(Dataset.id == dataset_id)
            result = await session.execute(stmt)
            retrieved = result.scalar_one_or_none()

            assert retrieved is not None
            assert retrieved.id == dataset_id
            assert retrieved.name == "Product Catalog"
            assert retrieved.storage_key == "datasets/catalog_v1.csv"
            assert retrieved.row_count == 150
            assert retrieved.column_count == 5
            assert retrieved.schema_metadata == {"columns": [{"name": "sku", "type": "string"}]}
            assert retrieved.quality_metadata == {"null_count": 0}

        await engine.dispose()

    asyncio.run(_test())
