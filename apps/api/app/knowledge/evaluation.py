"""Retrieval evaluation metrics (pure functions; no I/O besides the supplied retriever).

Used by the unit-test evaluation suite and by an offline evaluation script. Metrics:

- hit@k: fraction of answerable queries whose expected document appears in the top k sources.
- MRR: mean reciprocal rank of the first source from the expected document (0 when absent).
- expected-location hit rate: fraction of answerable queries where a returned source matches
  the expected document AND the expected page and/or section (``@1``: the first source does).
- insufficient-context precision: fraction of unanswerable queries for which retrieval
  returned no sources (so generation answers "insufficient context" without calling the LLM).
- answerable coverage: fraction of answerable queries for which retrieval returned >= 1 source.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from app.knowledge.types import RetrievalResult, RetrievedSource


def _validate(ranked: Sequence[Sequence[str]], expected: Sequence[set[str]]) -> None:
    if len(ranked) != len(expected):
        raise ValueError("ranked and expected must have the same length")


def hit_rate_at_k(ranked: Sequence[Sequence[str]], expected: Sequence[set[str]], k: int) -> float:
    """Fraction of queries with at least one expected key in the first ``k`` ranked keys."""
    _validate(ranked, expected)
    if k < 1:
        raise ValueError("k must be >= 1")
    if not ranked:
        return 0.0
    hits = sum(1 for keys, want in zip(ranked, expected, strict=True) if set(keys[:k]) & want)
    return hits / len(ranked)


def reciprocal_rank(keys: Sequence[str], want: set[str]) -> float:
    for position, key in enumerate(keys, start=1):
        if key in want:
            return 1.0 / position
    return 0.0


def mean_reciprocal_rank(ranked: Sequence[Sequence[str]], expected: Sequence[set[str]]) -> float:
    _validate(ranked, expected)
    if not ranked:
        return 0.0
    total = sum(reciprocal_rank(keys, want) for keys, want in zip(ranked, expected, strict=True))
    return total / len(ranked)


@dataclass(frozen=True)
class LabelledQuery:
    query_id: str
    question: str
    expected_document: str | None  # document name; None = unanswerable from the corpus
    expected_page: int | None = None
    expected_section: str | None = None  # must appear in the source's section_path

    @property
    def answerable(self) -> bool:
        return self.expected_document is not None


def matches_location(source: RetrievedSource, query: LabelledQuery) -> bool:
    if source.document_name != query.expected_document:
        return False
    if query.expected_page is not None and source.page_number != query.expected_page:
        return False
    return query.expected_section is None or query.expected_section in source.section_path


@dataclass(frozen=True)
class QueryEvaluation:
    query: LabelledQuery
    ranked_documents: list[str]
    similarities: list[float]
    reciprocal_rank: float
    location_hit: bool
    location_hit_at_1: bool
    returned: int


@dataclass
class EvaluationReport:
    results: list[QueryEvaluation] = field(default_factory=list)
    hit_at_1: float = 0.0
    hit_at_3: float = 0.0
    hit_at_5: float = 0.0
    mrr: float = 0.0
    expected_location_hit_rate: float = 0.0
    expected_location_hit_at_1: float = 0.0
    insufficient_context_precision: float = 0.0
    answerable_coverage: float = 0.0
    answerable_count: int = 0
    unanswerable_count: int = 0

    def metrics(self) -> dict[str, float]:
        return {
            "hit@1": self.hit_at_1,
            "hit@3": self.hit_at_3,
            "hit@5": self.hit_at_5,
            "mrr": self.mrr,
            "expected_location_hit_rate": self.expected_location_hit_rate,
            "expected_location_hit@1": self.expected_location_hit_at_1,
            "insufficient_context_precision": self.insufficient_context_precision,
            "answerable_coverage": self.answerable_coverage,
        }

    def to_table(self) -> str:
        lines = [f"{'query':<8} {'rr':>5} {'loc':>4} {'n':>2} {'top1':>6}  first document"]
        for r in self.results:
            top1 = f"{r.similarities[0]:.3f}" if r.similarities else "-"
            first = r.ranked_documents[0] if r.ranked_documents else "(none)"
            loc = "-" if not r.query.answerable else ("y" if r.location_hit else "n")
            lines.append(
                f"{r.query.query_id:<8} {r.reciprocal_rank:>5.2f} {loc:>4} {r.returned:>2} "
                f"{top1:>6}  {first}"
            )
        lines.append(f"answerable={self.answerable_count} unanswerable={self.unanswerable_count}")
        lines.extend(f"{name:<32} {value:.3f}" for name, value in self.metrics().items())
        return "\n".join(lines)


Retrieve = Callable[[str], Awaitable[RetrievalResult]]


async def evaluate_retrieval(
    retrieve: Retrieve, queries: Sequence[LabelledQuery]
) -> EvaluationReport:
    """Run every labelled query through ``retrieve`` and compute aggregate metrics."""
    report = EvaluationReport()
    ranked: list[list[str]] = []
    expected: list[set[str]] = []
    location_hits = 0
    location_hits_at_1 = 0
    covered = 0
    empty_for_unanswerable = 0

    for query in queries:
        result = await retrieve(query.question)
        documents = [s.document_name for s in result.sources]
        location_hit = query.answerable and any(matches_location(s, query) for s in result.sources)
        location_hit_at_1 = (
            query.answerable and bool(result.sources) and matches_location(result.sources[0], query)
        )
        want = {query.expected_document} if query.expected_document is not None else set()
        report.results.append(
            QueryEvaluation(
                query=query,
                ranked_documents=documents,
                similarities=[s.similarity for s in result.sources],
                reciprocal_rank=reciprocal_rank(documents, want),
                location_hit=location_hit,
                location_hit_at_1=location_hit_at_1,
                returned=len(result.sources),
            )
        )
        if query.answerable:
            ranked.append(documents)
            expected.append(want)
            location_hits += int(location_hit)
            location_hits_at_1 += int(location_hit_at_1)
            covered += int(bool(result.sources))
        else:
            empty_for_unanswerable += int(not result.sources)

    report.answerable_count = len(ranked)
    report.unanswerable_count = len(queries) - len(ranked)
    if ranked:
        report.hit_at_1 = hit_rate_at_k(ranked, expected, 1)
        report.hit_at_3 = hit_rate_at_k(ranked, expected, 3)
        report.hit_at_5 = hit_rate_at_k(ranked, expected, 5)
        report.mrr = mean_reciprocal_rank(ranked, expected)
        report.expected_location_hit_rate = location_hits / len(ranked)
        report.expected_location_hit_at_1 = location_hits_at_1 / len(ranked)
        report.answerable_coverage = covered / len(ranked)
    if report.unanswerable_count:
        report.insufficient_context_precision = empty_for_unanswerable / report.unanswerable_count
    return report
