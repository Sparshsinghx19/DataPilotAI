"""Retrieval evaluation with the REAL embedding model and a REAL (temporary) ChromaDB.

Indexes the synthetic evaluation corpus (tests/knowledge/eval_corpus.py) using the configured
Sentence Transformers model, then reports hit@k, MRR, expected-location hits and
insufficient-context precision across a sweep of similarity thresholds, plus the observed
top-1 similarity of every query. Use it to calibrate RAG_MIN_SIMILARITY.

Run from apps/api (downloads the model on first use, ~90 MB):

    uv run python scripts/evaluate_rag.py [--model sentence-transformers/all-MiniLM-L6-v2]

Nothing is written to the repository's storage/ directory or database.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401
from app.db.base import Base
from app.db.postgres import create_session_factory
from app.knowledge.embeddings import SentenceTransformerEmbeddings
from app.knowledge.evaluation import evaluate_retrieval
from app.knowledge.retrieval import KnowledgeRetriever
from app.knowledge.vector_store import ChromaVectorStore
from tests.knowledge.eval_corpus import ALL_QUERIES, EVAL_WORKSPACE_ID, index_corpus

THRESHOLDS = (0.0, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45)


async def main(model: str) -> None:
    with tempfile.TemporaryDirectory(prefix="datapilot-eval-", ignore_cleanup_errors=True) as tmp:
        embeddings = SentenceTransformerEmbeddings(model)  # default Hugging Face cache
        store = ChromaVectorStore(Path(tmp) / "chroma", "evaluation")
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)

        await asyncio.to_thread(embeddings.load)
        store.ensure_compatible(embeddings.model_id, embeddings.dimension)
        async with factory() as session:
            await index_corpus(session, embeddings, store)  # type: ignore[arg-type]
        print(f"model={embeddings.model_id} dim={embeddings.dimension} vectors={store.count()}")

        for threshold in THRESHOLDS:
            retriever = KnowledgeRetriever(
                embeddings,
                store,
                default_top_k=5,
                max_top_k=10,
                min_similarity=threshold,
                max_context_chars=12_000,
                question_max_chars=2_000,
            )

            async def retrieve(question: str, r: KnowledgeRetriever = retriever) -> object:
                async with factory() as session:
                    return await r.retrieve(session, question, workspace_id=EVAL_WORKSPACE_ID)

            report = await evaluate_retrieval(retrieve, ALL_QUERIES)  # type: ignore[arg-type]
            if threshold == 0.0:
                print("\nPer-query results with no threshold (top-1 similarity = raw cosine):")
                print(report.to_table())
                print("\nThreshold sweep:")
                print(f"{'min_sim':>7} " + " ".join(f"{k:>12}" for k in report.metrics()))
            values = " ".join(f"{v:>12.3f}" for v in report.metrics().values())
            print(f"{threshold:>7.2f} {values}")
        await engine.dispose()
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default="sentence-transformers/all-MiniLM-L6-v2")
    asyncio.run(main(parser.parse_args().model))
