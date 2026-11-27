"""Chunking: citation traceability, overlap, size bounds, fragment merging, determinism.

``HashingEmbeddings`` is the token counter: one token per whitespace-separated word.
"""

from __future__ import annotations

import itertools

import pytest

from app.knowledge.chunking import chunk_blocks
from app.knowledge.types import ChunkDraft, TextBlock
from tests.knowledge.fakes import HashingEmbeddings

COUNTER = HashingEmbeddings()


def sentence(prefix: str, index: int, length: int = 8) -> str:
    words = [f"{prefix}{index}w{i}" for i in range(length - 1)]
    return " ".join(words) + f" end{prefix}{index}."


def paragraph(prefix: str, sentences: int, length: int = 8) -> str:
    return " ".join(sentence(prefix, i, length) for i in range(sentences))


def chunk(
    blocks: list[TextBlock], *, chunk_size: int = 40, overlap: int = 8, min_tokens: int = 5
) -> list[ChunkDraft]:
    return chunk_blocks(
        blocks, COUNTER, chunk_size=chunk_size, overlap=overlap, min_tokens=min_tokens
    )


def test_empty_input_returns_no_chunks() -> None:
    assert chunk([]) == []
    assert chunk([TextBlock(text="   \n\n  "), TextBlock(text="")]) == []


def test_chunk_fields_and_sequential_indexes() -> None:
    blocks = [TextBlock(text=paragraph("a", 12), page_number=1)]
    chunks = chunk(blocks)

    assert len(chunks) > 1
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        assert c.content == c.content.strip()
        assert c.char_count == len(c.content)
        assert c.token_count == COUNTER.count_tokens(c.content)


def test_pages_are_preserved_and_never_mixed() -> None:
    blocks = [
        TextBlock(text=paragraph("p1x", 10), page_number=1),
        TextBlock(text=paragraph("p2x", 10), page_number=2),
        TextBlock(text="tiny tail", page_number=2),
        TextBlock(text="tiny head", page_number=3),
        TextBlock(text=paragraph("p3x", 3), page_number=3),
    ]
    chunks = chunk(blocks)

    assert {c.page_number for c in chunks} == {1, 2, 3}
    for c in chunks:
        prefixes = {w[:3] for w in c.content.split() if w.startswith("p")}
        assert prefixes <= {f"p{c.page_number}x"}
    # "tiny tail" (page 2) never merges into page 3 content.
    tail = next(c for c in chunks if "tail" in c.content)
    assert tail.page_number == 2
    head = next(c for c in chunks if "head" in c.content)
    assert head.page_number == 3
    assert "p3x0w0" in head.content


def test_markdown_section_paths_preserved() -> None:
    blocks = [
        TextBlock(text=paragraph("intro", 3), section_path=("Guide",)),
        TextBlock(text=paragraph("setup", 3), section_path=("Guide", "Setup")),
        TextBlock(text=paragraph("usage", 3), section_path=("Guide", "Usage")),
    ]
    chunks = chunk(blocks)

    assert [c.section_path for c in chunks] == [
        ("Guide",),
        ("Guide", "Setup"),
        ("Guide", "Usage"),
    ]
    assert all(c.page_number is None for c in chunks)
    assert "setup" not in chunks[0].content


def test_overlap_present_and_bounded() -> None:
    overlap = 10
    chunks = chunk([TextBlock(text=paragraph("o", 20))], chunk_size=40, overlap=overlap)

    assert len(chunks) >= 3
    for previous, current in itertools.pairwise(chunks):
        prev_words = previous.content.split()
        cur_words = current.content.split()
        shared = 0
        # The overlap is a suffix of the previous chunk that prefixes the current one.
        for size in range(min(len(prev_words), len(cur_words)), 0, -1):
            if prev_words[-size:] == cur_words[:size]:
                shared = size
                break
        assert 0 < shared <= overlap


def test_overlap_never_crosses_block_boundaries() -> None:
    blocks = [
        TextBlock(text=paragraph("a", 6), section_path=("A",)),
        TextBlock(text=paragraph("b", 6), section_path=("B",)),
    ]
    chunks = chunk(blocks)
    for c in chunks:
        if c.section_path == ("B",):
            assert not any(w.startswith("a") for w in c.content.split())


def test_overlap_zero_means_no_shared_text() -> None:
    chunks = chunk([TextBlock(text=paragraph("z", 20))], overlap=0)
    words = [w for c in chunks for w in c.content.split()]
    assert len(words) == len(set(words))
    assert " ".join(words) == paragraph("z", 20)


def test_no_chunk_exceeds_chunk_size() -> None:
    text = "\n\n".join(paragraph(f"q{i}", 3 + i % 4) for i in range(10))
    chunk_size, overlap = 30, 6
    chunks = chunk([TextBlock(text=text)], chunk_size=chunk_size, overlap=overlap)
    assert chunks
    # Only the trailing-fragment merge may exceed chunk_size, by at most ``overlap``.
    assert all(c.token_count <= chunk_size + overlap for c in chunks)
    assert sum(1 for c in chunks if c.token_count > chunk_size) <= 1


def test_all_content_is_covered() -> None:
    text = "\n\n".join(paragraph(f"c{i}", 4) for i in range(6))
    chunks = chunk([TextBlock(text=text)], chunk_size=25, overlap=5)
    covered = {w for c in chunks for w in c.content.split()}
    assert covered == set(text.split())


def test_huge_single_sentence_is_split_by_words() -> None:
    words = [f"w{i}" for i in range(250)]
    chunks = chunk([TextBlock(text=" ".join(words))], chunk_size=50, overlap=5)

    assert len(chunks) >= 5
    assert all(c.token_count <= 55 for c in chunks)
    covered = [w for c in chunks for w in c.content.split()]
    assert set(covered) == set(words)
    # Word-level overlap fallback still applies (no whole sentence fits in the overlap).
    assert chunks[1].content.split()[0] in chunks[0].content.split()


def test_tiny_blocks_merge_with_following_block_on_same_page() -> None:
    blocks = [
        TextBlock(text="# Install", section_path=("Install",)),
        TextBlock(text="## Requirements", section_path=("Install", "Requirements")),
        TextBlock(text=paragraph("req", 2), section_path=("Install", "Requirements")),
    ]
    chunks = chunk(blocks, min_tokens=5)

    assert len(chunks) == 1
    assert chunks[0].section_path == ("Install",)
    assert chunks[0].content.startswith("# Install\n\n## Requirements")


def test_tiny_block_not_merged_when_result_too_large() -> None:
    blocks = [
        TextBlock(text="Short heading", page_number=4),
        TextBlock(text=paragraph("big", 5), page_number=4),  # 40 tokens == chunk_size
    ]
    chunks = chunk(blocks, chunk_size=40, min_tokens=5)
    assert chunks[0].content == "Short heading"
    assert all(c.page_number == 4 for c in chunks)


def test_trailing_fragment_merged_into_previous_chunk() -> None:
    # Two full sentences then a 2-word fragment sentence.
    text = paragraph("t", 2, length=10) + " Tiny end."
    chunks = chunk([TextBlock(text=text)], chunk_size=20, overlap=4, min_tokens=5)

    assert len(chunks) == 1 or chunks[-1].content.endswith("Tiny end.")
    assert not any(c.content == "Tiny end." for c in chunks)
    assert chunks[-1].token_count <= 24


def test_trailing_fragment_kept_when_merge_too_large() -> None:
    text = paragraph("k", 2, length=10) + " Tiny end."
    chunks = chunk([TextBlock(text=text)], chunk_size=20, overlap=0, min_tokens=5)
    # 20 + 2 > chunk_size + overlap (20), so the fragment stays separate.
    assert chunks[-1].content == "Tiny end."


def test_deterministic_output() -> None:
    blocks = [
        TextBlock(text=paragraph("d", 9) + "\n\n" + paragraph("e", 4), page_number=1),
        TextBlock(text="x y", page_number=2),
        TextBlock(text=paragraph("f", 7), page_number=2),
    ]
    assert chunk(blocks) == chunk(blocks)


@pytest.mark.parametrize(
    ("chunk_size", "overlap", "min_tokens"),
    [(0, 0, 0), (10, 10, 0), (10, -1, 0), (10, 2, -1)],
)
def test_invalid_parameters_rejected(chunk_size: int, overlap: int, min_tokens: int) -> None:
    with pytest.raises(ValueError, match="must be"):
        chunk_blocks(
            [TextBlock(text="a b c")],
            COUNTER,
            chunk_size=chunk_size,
            overlap=overlap,
            min_tokens=min_tokens,
        )
