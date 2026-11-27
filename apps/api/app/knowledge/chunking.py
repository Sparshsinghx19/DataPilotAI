"""Deterministic, citation-preserving chunking of extracted text blocks.

Rules (all token counts use the supplied ``TokenCounter`` on the joined text):

1. **Page integrity.** A chunk never spans two different ``page_number`` values. Blocks are
   chunked independently, so a chunk also never spans two ``section_path`` values, except
   for rule 2.
2. **Anti-fragment block merge.** Consecutive *tiny* blocks (fewer than ``min_tokens``
   tokens) on the same page (``None`` counts as one page, e.g. Markdown/TXT) are merged with
   each other and with the following block of the same page, as long as the merged text
   fits in ``chunk_size`` tokens. The merged block keeps the ``section_path`` of its first
   (non-empty) block and the single shared ``page_number``. This keeps heading-only Markdown
   sections and stray PDF lines from becoming useless one-line chunks.
3. **Splitting inside a block.** Text is split into paragraphs (blank lines). Paragraphs
   larger than ``chunk_size`` are split into sentences; single sentences larger than
   ``chunk_size`` are split into word windows of at most ``chunk_size - overlap`` tokens
   (last resort; leaves room for the overlap). The resulting units are packed
   greedily into chunks of at most ``chunk_size`` tokens. A single word that alone exceeds
   ``chunk_size`` (possible with sub-word tokenizers) is emitted on its own.
4. **Overlap.** Each subsequent chunk of the same block starts with the trailing sentences
   of the previous chunk (falling back to trailing words when no whole sentence fits)
   totalling at most ``overlap`` tokens. Overlap is trimmed further if it would push the new
   chunk over ``chunk_size``, and it never crosses block boundaries. Every chunk contains at
   least one new unit, so the algorithm always terminates.
5. **Trailing fragments.** If the new (non-overlap) content of the last chunk of a block has
   fewer than ``min_tokens`` tokens, it is merged into the previous chunk of the same block
   when the result stays within ``chunk_size + overlap`` tokens; otherwise it is kept.
6. Content is whitespace-stripped; empty blocks/chunks are skipped; ``chunk_index`` runs
   sequentially from 0 across the whole document.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.knowledge.types import ChunkDraft, TextBlock, TokenCounter

_PARAGRAPH_BREAK = re.compile(r"\n[ \t\r\f\v]*\n\s*")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=\S)")
_PARAGRAPH_SEP = "\n\n"
_INLINE_SEP = " "


@dataclass(frozen=True)
class _Piece:
    """A unit of text plus the separator placed before it when it is not first in a chunk."""

    text: str
    sep: str


def _join(pieces: Sequence[_Piece]) -> str:
    if not pieces:
        return ""
    parts = [pieces[0].text]
    for piece in pieces[1:]:
        parts.append(piece.sep)
        parts.append(piece.text)
    return "".join(parts)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_BREAK.split(text) if s.strip()]


class _Chunker:
    def __init__(
        self, counter: TokenCounter, chunk_size: int, overlap: int, min_tokens: int
    ) -> None:
        self._counter = counter
        self._chunk_size = chunk_size
        self._overlap = overlap
        self._min_tokens = min_tokens

    def count(self, text: str) -> int:
        return self._counter.count_tokens(text)

    def fits(self, pieces: Sequence[_Piece], limit: int | None = None) -> bool:
        return self.count(_join(pieces)) <= (self._chunk_size if limit is None else limit)

    # -- block-level anti-fragment merge ------------------------------------------------------

    def merge_tiny_blocks(self, blocks: Sequence[TextBlock]) -> list[TextBlock]:
        cleaned = [
            TextBlock(text=b.text.strip(), page_number=b.page_number, section_path=b.section_path)
            for b in blocks
            if b.text.strip()
        ]
        result: list[TextBlock] = []
        pending: list[TextBlock] = []

        def merged(group: Sequence[TextBlock]) -> TextBlock:
            return TextBlock(
                text=_PARAGRAPH_SEP.join(b.text for b in group),
                page_number=group[0].page_number,
                section_path=group[0].section_path,
            )

        def flush() -> None:
            if pending:
                result.append(merged(pending))
                pending.clear()

        for block in cleaned:
            if pending and (
                block.page_number != pending[0].page_number
                or self.count(_PARAGRAPH_SEP.join([*(b.text for b in pending), block.text]))
                > self._chunk_size
            ):
                flush()
            if self.count(block.text) < self._min_tokens:
                pending.append(block)
                continue
            if pending:
                pending.append(block)
                flush()
            else:
                result.append(block)
        flush()
        return result

    # -- splitting ------------------------------------------------------------------------------

    def word_windows(self, sentence: str, first_sep: str) -> list[_Piece]:
        # Windows leave room for the overlap so consecutive windows can still share words.
        limit = max(1, self._chunk_size - self._overlap)
        windows: list[_Piece] = []
        current: list[str] = []
        for word in sentence.split():
            candidate = [*current, word]
            if current and self.count(_INLINE_SEP.join(candidate)) > limit:
                windows.append(
                    _Piece(_INLINE_SEP.join(current), first_sep if not windows else _INLINE_SEP)
                )
                current = [word]
            else:
                current = candidate
        if current:
            windows.append(
                _Piece(_INLINE_SEP.join(current), first_sep if not windows else _INLINE_SEP)
            )
        return windows

    def split_block(self, text: str) -> list[_Piece]:
        pieces: list[_Piece] = []
        for paragraph in _PARAGRAPH_BREAK.split(text):
            paragraph = paragraph.strip()
            if not paragraph:
                continue
            if self.count(paragraph) <= self._chunk_size:
                pieces.append(_Piece(paragraph, _PARAGRAPH_SEP))
                continue
            for index, sentence in enumerate(_sentences(paragraph)):
                sep = _PARAGRAPH_SEP if index == 0 else _INLINE_SEP
                if self.count(sentence) <= self._chunk_size:
                    pieces.append(_Piece(sentence, sep))
                else:
                    pieces.extend(self.word_windows(sentence, sep))
        return pieces

    # -- overlap --------------------------------------------------------------------------------

    def overlap_tail(self, previous: Sequence[_Piece]) -> list[_Piece]:
        if self._overlap <= 0 or not previous:
            return []
        sentences: list[_Piece] = []
        for piece in previous:
            for index, text in enumerate(_sentences(piece.text)):
                sentences.append(_Piece(text, piece.sep if index == 0 else _INLINE_SEP))
        tail: list[_Piece] = []
        for sentence in reversed(sentences):
            candidate = [sentence, *tail]
            if not self.fits(candidate, self._overlap):
                break
            tail = candidate
        if tail or not sentences:
            return tail
        # No whole sentence fits: fall back to the trailing words of the last sentence.
        words: list[str] = []
        for word in reversed(sentences[-1].text.split()):
            candidate_words = [word, *words]
            if self.count(_INLINE_SEP.join(candidate_words)) > self._overlap:
                break
            words = candidate_words
        return [_Piece(_INLINE_SEP.join(words), _INLINE_SEP)] if words else []

    # -- packing --------------------------------------------------------------------------------

    def pack(self, pieces: Sequence[_Piece]) -> list[list[_Piece]]:
        chunks: list[list[_Piece]] = []
        overlap_lengths: list[int] = []
        current: list[_Piece] = []
        current_overlap = 0
        for piece in pieces:
            if not current or self.fits([*current, piece]):
                current.append(piece)
                continue
            chunks.append(current)
            overlap_lengths.append(current_overlap)
            tail = self.overlap_tail(current)
            while tail and not self.fits([*tail, piece]):
                tail = tail[1:]
            current = [*tail, piece]
            current_overlap = len(tail)
        if current:
            chunks.append(current)
            overlap_lengths.append(current_overlap)

        if len(chunks) >= 2:
            fresh = chunks[-1][overlap_lengths[-1] :]
            if self.count(_join(fresh)) < self._min_tokens:
                combined = [*chunks[-2], *fresh]
                if self.fits(combined, self._chunk_size + self._overlap):
                    chunks[-2] = combined
                    chunks.pop()
        return chunks


def chunk_blocks(
    blocks: Sequence[TextBlock],
    counter: TokenCounter,
    *,
    chunk_size: int,
    overlap: int,
    min_tokens: int,
) -> list[ChunkDraft]:
    """Split extracted blocks into overlapping, citation-traceable chunks (see module doc)."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be >= 0 and smaller than chunk_size")
    if min_tokens < 0:
        raise ValueError("min_tokens must be >= 0")

    chunker = _Chunker(counter, chunk_size, overlap, min_tokens)
    drafts: list[ChunkDraft] = []
    for block in chunker.merge_tiny_blocks(blocks):
        for pieces in chunker.pack(chunker.split_block(block.text)):
            content = _join(pieces).strip()
            if not content:
                continue
            drafts.append(
                ChunkDraft(
                    chunk_index=len(drafts),
                    content=content,
                    page_number=block.page_number,
                    section_path=block.section_path,
                    char_count=len(content),
                    token_count=counter.count_tokens(content),
                )
            )
    return drafts
