"""SentenceTransformerEmbeddings with a fake model class (no downloads, no torch model).

One opt-in integration test loads the real all-MiniLM-L6-v2 model.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Sequence
from typing import Any, ClassVar

import pytest

from app.knowledge import embeddings as embeddings_module
from app.knowledge.embeddings import SentenceTransformerEmbeddings
from app.knowledge.types import EmbeddingError


class FakeTokenizer:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def encode(self, text: str, **kwargs: Any) -> list[int]:
        self.calls.append(kwargs)
        return list(range(len(text.split())))


class FakeModel:
    instances: ClassVar[list[FakeModel]] = []
    init_kwargs: ClassVar[list[dict[str, Any]]] = []
    fail_next: ClassVar[int] = 0
    init_delay: ClassVar[float] = 0.0

    def __init__(self, model_name: str, **kwargs: Any) -> None:
        if FakeModel.init_delay:
            time.sleep(FakeModel.init_delay)
        if FakeModel.fail_next:
            FakeModel.fail_next -= 1
            raise OSError("cannot reach /secret/path/model")
        self.model_name = model_name
        self.max_seq_length = 256
        self.tokenizer = FakeTokenizer()
        self.encode_calls: list[tuple[list[str], dict[str, Any]]] = []
        self.fail_encode = False
        FakeModel.instances.append(self)
        FakeModel.init_kwargs.append(kwargs)

    def get_embedding_dimension(self) -> int:
        return 4

    def encode(self, texts: Sequence[str], **kwargs: Any) -> list[list[float]]:
        if self.fail_encode:
            raise RuntimeError("boom")
        self.encode_calls.append((list(texts), kwargs))
        return [[float(len(t)), 0.0, 0.0, 0.0] for t in texts]


@pytest.fixture(autouse=True)
def fake_model(monkeypatch: pytest.MonkeyPatch) -> type[FakeModel]:
    FakeModel.instances = []
    FakeModel.init_kwargs = []
    FakeModel.fail_next = 0
    FakeModel.init_delay = 0.0
    monkeypatch.setattr(embeddings_module, "_sentence_transformer_factory", lambda: FakeModel)
    return FakeModel


def test_constructor_does_not_load_model() -> None:
    provider = SentenceTransformerEmbeddings("fake/model")
    assert provider.is_loaded is False
    assert provider.model_id == "fake/model"
    assert provider.max_input_tokens is None
    assert FakeModel.instances == []


def test_lazy_load_on_first_use_with_safe_arguments(tmp_path: Any) -> None:
    provider = SentenceTransformerEmbeddings("fake/model", device="cpu", cache_folder=tmp_path)
    assert provider.dimension == 4
    assert provider.is_loaded is True
    assert provider.max_input_tokens == 256
    assert len(FakeModel.instances) == 1
    kwargs = FakeModel.init_kwargs[0]
    assert kwargs["trust_remote_code"] is False
    assert kwargs["device"] == "cpu"
    assert kwargs["cache_folder"] == str(tmp_path)


def test_single_load_under_concurrency() -> None:
    FakeModel.init_delay = 0.05
    provider = SentenceTransformerEmbeddings("fake/model")
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            provider.embed_query("hello world")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(FakeModel.instances) == 1


def test_embed_documents_batches_and_normalises() -> None:
    provider = SentenceTransformerEmbeddings("fake/model", batch_size=2)
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]
    vectors = provider.embed_documents(texts)

    assert vectors == [[float(len(t)), 0.0, 0.0, 0.0] for t in texts]
    assert all(isinstance(v, float) for row in vectors for v in row)
    model = FakeModel.instances[0]
    assert [batch for batch, _ in model.encode_calls] == [["a", "bb"], ["ccc", "dddd"], ["eeeee"]]
    for _, kwargs in model.encode_calls:
        assert kwargs["normalize_embeddings"] is True
        assert kwargs["show_progress_bar"] is False


def test_empty_documents_do_not_load_model() -> None:
    provider = SentenceTransformerEmbeddings("fake/model")
    assert provider.embed_documents([]) == []
    assert provider.is_loaded is False


def test_embed_query_returns_single_vector() -> None:
    provider = SentenceTransformerEmbeddings("fake/model")
    assert provider.embed_query("abc") == [3.0, 0.0, 0.0, 0.0]


def test_count_tokens_uses_tokenizer_without_special_tokens_or_truncation() -> None:
    provider = SentenceTransformerEmbeddings("fake/model")
    assert provider.count_tokens("one two three") == 3
    call = FakeModel.instances[0].tokenizer.calls[0]
    assert call == {"add_special_tokens": False, "truncation": False, "verbose": False}


def test_load_failure_raises_and_allows_retry(caplog: pytest.LogCaptureFixture) -> None:
    FakeModel.fail_next = 1
    provider = SentenceTransformerEmbeddings("fake/model")

    with pytest.raises(EmbeddingError) as excinfo:
        provider.embed_query("x")
    assert excinfo.value.code == "embedding_model_unavailable"
    assert "secret" not in excinfo.value.message
    assert "secret" not in caplog.text
    assert provider.is_loaded is False

    assert provider.embed_query("x") == [1.0, 0.0, 0.0, 0.0]
    assert provider.is_loaded is True


def test_encode_failure_maps_to_embedding_failed() -> None:
    provider = SentenceTransformerEmbeddings("fake/model")
    provider.load()
    FakeModel.instances[0].fail_encode = True
    with pytest.raises(EmbeddingError) as excinfo:
        provider.embed_documents(["x"])
    assert excinfo.value.code == "embedding_failed"


def test_invalid_batch_size_rejected() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        SentenceTransformerEmbeddings("fake/model", batch_size=0)


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("DATAPILOT_INTEGRATION") != "1",
    reason="set DATAPILOT_INTEGRATION=1 to download and load the real embedding model",
)
def test_real_minilm_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # use the real SentenceTransformer class
    provider = SentenceTransformerEmbeddings("sentence-transformers/all-MiniLM-L6-v2")

    def cosine(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert provider.dimension == 384
    base = provider.embed_query("How do I reset my password?")
    paraphrase = provider.embed_query("What are the steps to change a forgotten password?")
    unrelated = provider.embed_query("The quarterly revenue grew by twelve percent.")
    assert math.isclose(cosine(base, base), 1.0, rel_tol=1e-3)
    assert cosine(base, paraphrase) > cosine(base, unrelated)
    assert provider.max_input_tokens is not None
    assert provider.count_tokens("hello world") >= 2
