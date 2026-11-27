"""Full-stack knowledge test harness: real app, real routes/services/ingestion/retrieval,
SQLite database, and deterministic fakes for embeddings, vector store and LLM."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.db.base import Base
from app.knowledge.runtime import KnowledgeRuntime, build_knowledge_runtime
from app.main import create_app
from tests.conftest import make_settings
from tests.knowledge.fakes import HashingEmbeddings, InMemoryVectorStore, ScriptedLLM

CLIENT_HEADERS = {"X-DataPilot-Client": "web"}


@dataclass
class Harness:
    client: TestClient
    settings: Settings
    engine: AsyncEngine
    llm: ScriptedLLM
    vectors: InMemoryVectorStore
    embeddings: HashingEmbeddings
    runtime_box: dict[str, KnowledgeRuntime]

    @property
    def runtime(self) -> KnowledgeRuntime:
        return self.runtime_box["runtime"]

    def run(self, coro: Any) -> Any:
        """Run a coroutine on the app's event loop (the aiosqlite connection lives there)."""
        portal = self.client.portal
        assert portal is not None
        return portal.call(lambda: coro)

    def upload(self, name: str, data: bytes, **form: str) -> Any:
        return self.client.post(
            "/api/v1/documents",
            files={"file": (name, data, "application/octet-stream")},
            data=form,
        )


def make_sqlite_engine() -> AsyncEngine:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    async def _create() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create())
    return engine


@pytest.fixture
def harness_settings(tmp_path: Path) -> Settings:
    return make_settings(
        storage_dir=tmp_path / "storage",
        chroma_persist_dir=tmp_path / "chroma",
        rag_min_similarity=0.2,
        chunk_size_tokens=60,
        chunk_overlap_tokens=10,
        chunk_min_tokens=5,
        llm_base_url="http://llm.test/v1",
    )


def build_harness(settings: Settings, *, llm: ScriptedLLM | None = None) -> Iterator[Harness]:
    engine = make_sqlite_engine()
    scripted = llm or ScriptedLLM()
    vectors = InMemoryVectorStore()
    embeddings = HashingEmbeddings()
    box: dict[str, KnowledgeRuntime] = {}

    def factory(s: Settings, sessions: async_sessionmaker[Any]) -> KnowledgeRuntime:
        box["runtime"] = build_knowledge_runtime(
            s,
            sessions,
            embeddings=embeddings,
            vector_store=vectors,
            llm=scripted,
            inline_ingestion=True,
        )
        return box["runtime"]

    app = create_app(settings, engine_factory=lambda _: engine, knowledge_factory=factory)
    with TestClient(app, headers=CLIENT_HEADERS) as client:
        yield Harness(client, settings, engine, scripted, vectors, embeddings, box)


@pytest.fixture
def harness(harness_settings: Settings) -> Iterator[Harness]:
    yield from build_harness(harness_settings)
