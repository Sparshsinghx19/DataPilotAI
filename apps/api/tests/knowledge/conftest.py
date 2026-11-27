"""Full-stack knowledge test harness: real app, real routes/services/ingestion/retrieval,
SQLite database, and deterministic fakes for embeddings, vector store and LLM."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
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
from tests.auth_helpers import (
    DEFAULT_EMAIL,
    DEFAULT_WORKSPACE_ID,
    SECOND_PASSWORD,
    login,
    register,
    seed_identity,
)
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
    tokens: dict[str, str] = field(default_factory=dict)
    identities: dict[str, Any] = field(default_factory=dict)

    @property
    def runtime(self) -> KnowledgeRuntime:
        return self.runtime_box["runtime"]

    @property
    def documents_dir(self) -> Path:
        """Where the default workspace's uploads are stored."""
        return self.settings.storage_dir / "ws" / self.workspace_id / "documents"

    @property
    def workspace_id(self) -> str:
        """Default (seeded) user's workspace."""
        return str(DEFAULT_WORKSPACE_ID)

    def start(self) -> None:
        self.identities[DEFAULT_EMAIL] = login(self.client)
        self.tokens[DEFAULT_EMAIL] = self._cookie()

    def _cookie(self) -> str:
        token = self.client.cookies.get(self.settings.session_cookie_name)
        assert token
        return token

    def as_user(self, email: str = DEFAULT_EMAIL, password: str = SECOND_PASSWORD) -> Any:
        """Switch the client to ``email`` (registering it on first use). Returns /auth data."""
        self.client.cookies.clear()
        if email not in self.tokens:
            self.identities[email] = register(self.client, email, password)
            self.tokens[email] = self._cookie()
        else:
            self.client.cookies.set(self.settings.session_cookie_name, self.tokens[email])
        return self.identities[email]

    def anonymous(self) -> None:
        self.client.cookies.clear()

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
        await seed_identity(engine)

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
        harness = Harness(client, settings, engine, scripted, vectors, embeddings, box)
        harness.start()
        yield harness


@pytest.fixture
def harness(harness_settings: Settings) -> Iterator[Harness]:
    yield from build_harness(harness_settings)
