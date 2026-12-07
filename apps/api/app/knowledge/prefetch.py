"""Download the configured embedding model at build time (hosted deployments).

``uv run python -m app.knowledge.prefetch`` stores the model under ``STORAGE_DIR/models``, the
cache the runtime reads, so a fresh instance starts without a network download. It opens no
database, Redis or provider connection. Settings are read through ``Settings`` as everywhere
else; the production guard is evaluated by the server at startup, not by this build step.
"""

from __future__ import annotations

from app.core.config import Settings
from app.knowledge.embeddings import OnnxEmbeddings, SentenceTransformerEmbeddings


def main() -> None:
    settings = Settings(app_env="development")
    cache = settings.storage_dir / "models"
    model = settings.embedding_model_name
    provider = (
        OnnxEmbeddings(model, cache_folder=cache, threads=settings.embedding_threads)
        if settings.embedding_backend == "onnx"
        else SentenceTransformerEmbeddings(model, cache_folder=cache)
    )
    print(
        f"Embedding model ready: {model} ({settings.embedding_backend}), "
        f"dimension {provider.dimension}"
    )


if __name__ == "__main__":
    main()
