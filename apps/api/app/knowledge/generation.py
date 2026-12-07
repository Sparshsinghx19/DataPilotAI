"""Grounded answer generation with server-side citation validation.

The model only ever sees retrieved sources; its citations are then checked against the ids the
server actually provided. Invented ids are removed, and an answer with no valid citation is
never shown (it is reported as insufficient context instead).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Collection, Sequence
from datetime import UTC, datetime

from app.knowledge.prompts import INSUFFICIENT_CONTEXT_TOKEN, build_messages
from app.knowledge.types import (
    ChatRequest,
    ChatResult,
    GroundedAnswer,
    HistoryTurn,
    LLMError,
    LLMProvider,
    RetrievalResult,
)

logger = logging.getLogger(__name__)

INSUFFICIENT_CONTEXT_MESSAGE = (
    "The uploaded documents don't contain enough information to answer this question. "
    "Try rephrasing the question, or upload documentation that covers this topic."
)

_CITATION_GROUP = re.compile(r"\[\s*([sS]\s*\d+(?:\s*[,;]\s*[sS]\s*\d+)*)\s*\]")
_CITATION_ID = re.compile(r"[sS]\s*(\d+)")
_SPACE_BEFORE_PUNCT = re.compile(r"[ \t]+([.,;:!?)])")
_MULTI_SPACE = re.compile(r"[ \t]{2,}")
_TOKEN_NOISE = re.compile(r"[\s\W_]+")


_UNVALIDATED_MARKER = re.compile(r"\[\s*[Ss]\s*\d[^\]\n]{0,40}\]")
_VALID_MARKER = re.compile(r"\[S\d+\]")


def parse_citations(text: str, valid_ids: Collection[str]) -> tuple[str, list[str], list[str]]:
    """Validate citation markers.

    Returns ``(cleaned_text, cited_ids, unknown_ids)``. Valid markers are normalised to
    ``[S1][S3]`` form; unknown ids are removed from the text. Both id lists are unique and in
    order of first appearance.
    """
    valid = {v.upper() for v in valid_ids}
    cited: list[str] = []
    unknown: list[str] = []

    def replace(match: re.Match[str]) -> str:
        kept: list[str] = []
        for number in _CITATION_ID.findall(match.group(1)):
            source_id = f"S{int(number)}"
            if source_id in valid:
                if source_id not in kept:
                    kept.append(source_id)
                if source_id not in cited:
                    cited.append(source_id)
            elif source_id not in unknown:
                unknown.append(source_id)
        return "".join(f"[{sid}]" for sid in kept)

    cleaned = _CITATION_GROUP.sub(replace, text)
    # Drop remaining source-like markers that were not validated (e.g. "[S1-S3]"), so only
    # server-verified "[Sn]" markers reach the client.
    cleaned = _UNVALIDATED_MARKER.sub(
        lambda m: m.group(0) if _VALID_MARKER.fullmatch(m.group(0)) else "", cleaned
    )
    lines = [
        _MULTI_SPACE.sub(" ", _SPACE_BEFORE_PUNCT.sub(r"\1", line)).rstrip()
        for line in cleaned.splitlines()
    ]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return cleaned, cited, unknown


def _is_insufficient(text: str) -> bool:
    remainder = text.replace(INSUFFICIENT_CONTEXT_TOKEN, " ")
    if remainder == text:
        normalised = _TOKEN_NOISE.sub("", text).upper()
        return normalised == INSUFFICIENT_CONTEXT_TOKEN.replace("_", "")
    return not _TOKEN_NOISE.sub("", remainder)


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 3)


async def generate_grounded_answer(
    *,
    question: str,
    retrieval: RetrievalResult,
    history: Sequence[HistoryTurn],
    llm: LLMProvider | None,
    temperature: float,
    max_tokens: int,
    max_history_turns: int,
) -> GroundedAnswer:
    start = time.perf_counter()
    sources = list(retrieval.sources)

    def insufficient(result: ChatResult | None, unknown: list[str]) -> GroundedAnswer:
        return GroundedAnswer(
            status="insufficient_context",
            answer=INSUFFICIENT_CONTEXT_MESSAGE,
            sources=sources,
            cited=[],
            unknown_citations=unknown,
            retrieval=retrieval.diagnostics,
            llm=result,
            generation_ms=_elapsed_ms(start),
            created_at=datetime.now(UTC),
        )

    if not sources:
        logger.info("knowledge.generation.no_sources")
        return insufficient(None, [])
    if llm is None:
        raise LLMError("llm_not_configured", "No language model is configured.")

    request = ChatRequest(
        messages=build_messages(question, sources, history, max_history_turns=max_history_turns),
        temperature=temperature,
        max_tokens=max_tokens,
    )
    result = await llm.complete(request)

    if _is_insufficient(result.content):
        logger.info("knowledge.generation.model_insufficient", extra={"sources": len(sources)})
        return insufficient(result, [])

    text = result.content.replace(INSUFFICIENT_CONTEXT_TOKEN, "")
    by_id = {source.source_id: source for source in sources}
    cleaned, cited_ids, unknown = parse_citations(text, by_id.keys())
    if not cited_ids or not cleaned:
        logger.info(
            "knowledge.generation.uncited",
            extra={"sources": len(sources), "unknown_citations": len(unknown)},
        )
        return insufficient(result, unknown)

    answer = GroundedAnswer(
        status="answered",
        answer=cleaned,
        sources=sources,
        cited=[by_id[sid] for sid in cited_ids],
        unknown_citations=unknown,
        retrieval=retrieval.diagnostics,
        llm=result,
        generation_ms=_elapsed_ms(start),
        created_at=datetime.now(UTC),
    )
    logger.info(
        "knowledge.generation.answered",
        extra={
            "sources": len(sources),
            "cited": len(cited_ids),
            "unknown_citations": len(unknown),
            "generation_ms": answer.generation_ms,
        },
    )
    return answer


RETRIEVAL_ONLY_MESSAGE = (
    "AI-generated answers are off for this workspace, so no AI model was used. These are the "
    "passages from your documents that best match the question."
)


def retrieval_only_answer(retrieval: RetrievalResult) -> GroundedAnswer:
    """The matching passages as the answer, without any model call (external AI not consented).

    Every source is returned as a citation so the reader can open the evidence directly."""
    sources = list(retrieval.sources)
    if not sources:
        return GroundedAnswer(
            status="insufficient_context",
            answer=INSUFFICIENT_CONTEXT_MESSAGE,
            sources=[],
            cited=[],
            unknown_citations=[],
            retrieval=retrieval.diagnostics,
            llm=None,
            generation_ms=0.0,
            created_at=datetime.now(UTC),
        )
    return GroundedAnswer(
        status="retrieval_only",
        answer=RETRIEVAL_ONLY_MESSAGE,
        sources=sources,
        cited=sources,
        unknown_citations=[],
        retrieval=retrieval.diagnostics,
        llm=None,
        generation_ms=0.0,
        created_at=datetime.now(UTC),
    )
