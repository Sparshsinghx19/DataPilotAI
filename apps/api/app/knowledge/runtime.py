"""Process-wide knowledge components, created once in the application lifespan.

Heavy objects (embedding model, Chroma client, HTTP client) are created lazily by their own
classes and reused for every request. Tests inject fakes through ``build_knowledge_runtime``.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.object_storage import ObjectStorage, create_object_storage
from app.knowledge.ingestion import IngestionConfig, IngestionPipeline, IngestionRunner
from app.knowledge.retrieval import KnowledgeRetriever
from app.knowledge.storage import DocumentStorage
from app.knowledge.types import (
    EmbeddingProvider,
    ExtractionLimits,
    LLMProvider,
    VectorStore,
)
from app.schemas.knowledge import ComponentState

logger = logging.getLogger(__name__)


@dataclass
class KnowledgeRuntime:
    settings: Settings
    storage: DocumentStorage
    embeddings: EmbeddingProvider
    vector_store: VectorStore
    llm: LLMProvider | None
    retriever: KnowledgeRetriever
    runner: IngestionRunner
    sessions: async_sessionmaker[AsyncSession] | None = None
    _probe_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _last_probe: tuple[ComponentState, int | None] = ("unavailable", None)

    @property
    def llm_endpoint_host(self) -> str | None:
        if self.settings.llm_base_url is None:
            return None
        parts = urlsplit(self.settings.llm_base_url)
        return parts.hostname + (f":{parts.port}" if parts.port else "") if parts.hostname else None

    async def probe_vector_store(self, timeout_s: float) -> tuple[ComponentState, int | None]:
        """Single-flight vector-store probe.

        ``asyncio.timeout`` cannot cancel a worker thread, so concurrent status polls must not
        each park a thread behind a long-running upsert: while one probe is in flight, others
        return the last known result.
        """
        if self._probe_lock.locked():
            return self._last_probe
        async with self._probe_lock:
            try:
                async with asyncio.timeout(timeout_s):
                    count = await asyncio.to_thread(self.vector_store.count)
                self._last_probe = ("ok", count)
            except TimeoutError:
                # First open of a persistent Chroma directory can take several seconds; a
                # timeout before any successful probe means "still starting", not "down".
                state: ComponentState = (
                    "not_loaded" if self._last_probe[0] != "ok" else "unavailable"
                )
                logger.warning("Vector store probe timed out", extra={"state": state})
                self._last_probe = (state, None)
            except Exception as exc:
                logger.warning(
                    "Vector store probe failed", extra={"error_type": type(exc).__name__}
                )
                self._last_probe = ("unavailable", None)
            return self._last_probe

    async def aclose(self) -> None:
        await self.runner.shutdown()
        closer = getattr(self.llm, "aclose", None)
        if closer is not None:
            await closer()
        close_store = getattr(self.vector_store, "close", None)
        if close_store is not None:
            close_store()


def build_knowledge_runtime(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    embeddings: EmbeddingProvider | None = None,
    vector_store: VectorStore | None = None,
    llm: LLMProvider | None = None,
    use_configured_llm: bool = True,
    inline_ingestion: bool = False,
    object_storage: ObjectStorage | None = None,
) -> KnowledgeRuntime:
    if embeddings is None:
        if settings.embedding_backend == "onnx":
            from app.knowledge.embeddings import OnnxEmbeddings

            embeddings = OnnxEmbeddings(
                settings.embedding_model_name,
                batch_size=settings.embedding_batch_size,
                cache_folder=settings.storage_dir / "models",
                threads=settings.embedding_threads,
            )
        else:
            from app.knowledge.embeddings import SentenceTransformerEmbeddings

            embeddings = SentenceTransformerEmbeddings(
                settings.embedding_model_name,
                device=settings.embedding_device,
                batch_size=settings.embedding_batch_size,
                cache_folder=settings.storage_dir / "models",
            )
    if vector_store is None:
        if settings.vector_backend == "pgvector":
            from app.db.postgres import sync_conninfo
            from app.knowledge.pgvector_store import PgVectorStore

            vector_store = PgVectorStore(
                lambda: sync_conninfo(settings),
                connect_timeout=max(5.0, settings.health_check_timeout_seconds),
            )
        else:
            from app.knowledge.vector_store import ChromaVectorStore

            vector_store = ChromaVectorStore(
                settings.chroma_persist_dir, settings.chroma_collection_name
            )
    if llm is None and use_configured_llm:
        from app.knowledge.llm import create_llm_provider

        llm = create_llm_provider(settings)

    storage = DocumentStorage(object_storage or create_object_storage(settings))
    pipeline = IngestionPipeline(
        session_factory=session_factory,
        storage=storage,
        embeddings=embeddings,
        vector_store=vector_store,
        config=IngestionConfig(
            chunk_size_tokens=settings.chunk_size_tokens,
            chunk_overlap_tokens=settings.chunk_overlap_tokens,
            chunk_min_tokens=settings.chunk_min_tokens,
            extraction=ExtractionLimits(
                max_pages=settings.pdf_max_pages, max_chars=settings.extraction_max_chars
            ),
            max_workspace_chunks=settings.quota_max_chunks,
        ),
    )
    retriever = KnowledgeRetriever(
        embeddings,
        vector_store,
        default_top_k=settings.rag_top_k,
        max_top_k=settings.rag_max_top_k,
        min_similarity=settings.rag_min_similarity,
        max_context_chars=settings.rag_max_context_chars,
        question_max_chars=settings.rag_question_max_chars,
    )
    return KnowledgeRuntime(
        settings=settings,
        storage=storage,
        embeddings=embeddings,
        vector_store=vector_store,
        llm=llm,
        retriever=retriever,
        runner=IngestionRunner(pipeline, inline=inline_ingestion),
        sessions=session_factory,
    )
