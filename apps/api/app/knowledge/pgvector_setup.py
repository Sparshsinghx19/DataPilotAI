"""Create the pgvector tables on a database migrated before the extension was available.

``uv run python -m app.knowledge.pgvector_setup`` (idempotent; uses the API's settings).
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.core.config import get_settings
from app.db.postgres import create_db_engine
from app.knowledge.pgvector_store import SCHEMA_DDL


async def main() -> None:
    engine = create_db_engine(get_settings())
    try:
        async with engine.begin() as connection:
            for statement in SCHEMA_DDL:
                await connection.execute(text(statement))
    finally:
        await engine.dispose()
    print("pgvector tables are ready.")


if __name__ == "__main__":
    asyncio.run(main())
