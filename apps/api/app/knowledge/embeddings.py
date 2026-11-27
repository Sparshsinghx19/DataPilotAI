"""Local Sentence Transformers embedding provider.

The model is loaded lazily (first use), exactly once per instance even under concurrent
callers, and never with ``trust_remote_code``. ``sentence_transformers`` (and therefore
torch) is imported only when the model is loaded, so importing this module is cheap.

Encoding uses plain ``SentenceTransformer.encode`` with ``normalize_embeddings=True``.
``encode_query``/``encode_document`` only differ when the model defines prompts; the default
model (all-MiniLM-L6-v2) defines none, so ``encode`` is equivalent and keeps one code path.

All methods are blocking (CPU-bound); async callers must use ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.knowledge.types import EmbeddingError

logger = logging.getLogger(__name__)


def _sentence_transformer_factory() -> Callable[..., Any]:
    """Return the ``SentenceTransformer`` class (imported lazily; patched in tests)."""
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer


class SentenceTransformerEmbeddings:
    """``EmbeddingProvider`` backed by a local Sentence Transformers model."""

    def __init__(
        self,
        model_name: str,
        *,
        device: str = "cpu",
        batch_size: int = 32,
        cache_folder: Path | None = None,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self._model_name = model_name
        self._device = device
        self._batch_size = batch_size
        self._cache_folder = cache_folder
        self._model: Any | None = None
        self._lock = threading.Lock()

    # -- lifecycle ------------------------------------------------------------------------------

    def load(self) -> None:
        """Load the model once. Failures are not cached: the next call retries."""
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            try:
                factory = _sentence_transformer_factory()
                model = factory(
                    self._model_name,
                    device=self._device,
                    cache_folder=str(self._cache_folder) if self._cache_folder else None,
                    trust_remote_code=False,
                )
            except Exception as exc:
                logger.warning(
                    "Embedding model could not be loaded",
                    extra={"model": self._model_name, "error_type": type(exc).__name__},
                )
                raise EmbeddingError("embedding_model_unavailable") from exc
            self._model = model
            logger.info("Embedding model loaded", extra={"model": self._model_name})

    def _loaded_model(self) -> Any:
        self.load()
        return self._model

    # -- EmbeddingProvider ----------------------------------------------------------------------

    @property
    def model_id(self) -> str:
        return self._model_name

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def dimension(self) -> int:
        model = self._loaded_model()
        getter = getattr(model, "get_embedding_dimension", None)
        if not callable(getter):  # sentence-transformers < 5.x
            getter = getattr(model, "get_sentence_embedding_dimension", None)
        value = getter() if callable(getter) else None
        if not isinstance(value, int) or value <= 0:
            raise EmbeddingError("embedding_model_unavailable")
        return value

    @property
    def max_input_tokens(self) -> int | None:
        if self._model is None:
            return None
        value = getattr(self._model, "max_seq_length", None)
        return value if isinstance(value, int) and value > 0 else None

    def count_tokens(self, text: str) -> int:
        model = self._loaded_model()
        try:
            # verbose=False suppresses transformers' "sequence length is longer than the
            # specified maximum" warning; counting must never truncate.
            ids = model.tokenizer.encode(
                text, add_special_tokens=False, truncation=False, verbose=False
            )
            return len(ids)
        except Exception as exc:
            logger.warning("Token counting failed", extra={"error_type": type(exc).__name__})
            raise EmbeddingError("embedding_failed") from exc

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._loaded_model()
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(texts), self._batch_size):
                batch = list(texts[start : start + self._batch_size])
                encoded = model.encode(
                    batch,
                    batch_size=self._batch_size,
                    normalize_embeddings=True,
                    convert_to_numpy=True,
                    show_progress_bar=False,
                )
                rows = [[float(value) for value in row] for row in encoded]
                if len(rows) != len(batch):
                    raise ValueError("embedding count mismatch")
                vectors.extend(rows)
        except EmbeddingError:
            raise
        except Exception as exc:
            logger.warning("Embedding failed", extra={"error_type": type(exc).__name__})
            raise EmbeddingError("embedding_failed") from exc
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
