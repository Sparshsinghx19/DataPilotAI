# RAG Evaluation

Retrieval quality and the calibration of `RAG_MIN_SIMILARITY`. Corpus and queries live in
`apps/api/tests/knowledge/eval_corpus.py`; metric code in `apps/api/app/knowledge/evaluation.py`.
Architecture: [rag-architecture.md](rag-architecture.md). Setup: [knowledge-assistant.md](knowledge-assistant.md).

## 1. Methodology

Synthetic corpus of 4 documents, indexed through the real chunk/index path:

| Document | Notes |
|----------|-------|
| Validation policy | Has page numbers |
| SQL guidelines | Markdown, section headings |
| ETL runbook | |
| Data dictionary | |

Queries: 12 answerable (each labelled with expected document and page or section) and 4
unanswerable (no supporting content in the corpus). A separate prompt-injection document is used only
by deterministic generation/API tests, not by these metrics.

## 2. Metrics

- **hit@k**: share of answerable queries whose expected document appears in the top k results.
- **MRR**: mean reciprocal rank of the first result from the expected document.
- **Expected-location hit rate**: share of answerable queries where a retrieved result matches the
  expected page or section, not just the document.
- **Insufficient-context precision**: share of unanswerable queries correctly yielding no evidence
  above the threshold.
- **Answerable coverage**: share of answerable queries that still return evidence above the threshold.

## 3. Results

### (a) Unit-test regression run (NOT real-model metrics)

Bag-of-words hashing embedder (a test fake), `min_similarity` 0.30. This only checks that the
pipeline and metric code behave; it says nothing about production embedding quality.

| Metric | Value |
|--------|-------|
| hit@1 / hit@3 / hit@5 | 1.000 / 1.000 / 1.000 |
| MRR | 1.000 |
| Expected-location hit | 0.917 |
| Insufficient-context precision | 0.750 |

U01 ("company holiday policy") is a lexical false positive at similarity 0.387.

### (b) Real model: all-MiniLM-L6-v2 + ChromaDB

Reproduce from `apps/api` (downloads the model on first use, about 90 MB; writes nothing to repo storage):

```bash
uv run python scripts/evaluate_rag.py
```

| Metric | Value |
|--------|-------|
| hit@1 / hit@3 / hit@5 | 1.000 / 1.000 / 1.000 |
| MRR | 1.000 |
| Expected-location hit | 1.000 |
| Answerable coverage | 1.000 at every threshold 0.0 to 0.45 |

Threshold sweep:

| `min_similarity` | Insufficient-context precision |
|------------------|--------------------------------|
| 0.00 | 0.000 |
| 0.15 to 0.20 | 0.500 |
| 0.25 to 0.35 | 0.750 |
| 0.40 to 0.45 | 1.000 |

Top-1 cosine: answerable 0.520 to 0.826; unanswerable 0.056 to 0.395 (U01 is the highest at 0.395).

**Chosen default: `RAG_MIN_SIMILARITY=0.40`**, the first threshold with precision 1.000 and coverage 1.000.

Caveats: the margin is small (highest unanswerable 0.395, lowest answerable 0.520, threshold in
between); the corpus is tiny and synthetic; 16 queries cannot support statistical claims.
Recalibrate on real documents and real questions before relying on the value.

## 4. Generation behaviour

Covered by deterministic tests with a scripted LLM (no model needed), in `apps/api/tests/knowledge/`:

- valid `[Sn]` markers map to the right citations;
- unknown citations are removed and counted (`unknown_citations_removed`);
- an answer with no valid citation becomes `insufficient_context`;
- the `INSUFFICIENT_CONTEXT` token from the model is honoured;
- a chunk containing injection text is treated as data and does not change behaviour.

### Live LLM results

Manual spot checks on 2026-11-25 against the live API. Stack: real all-MiniLM-L6-v2, persistent
ChromaDB, Ollama on CPU. PostgreSQL was replaced by SQLite because Docker was unavailable. One
indexed Markdown document (`loading-standard.md`, 2 chunks). These are three single questions,
not a benchmark.

| Model | Question | Result |
|-------|----------|--------|
| `qwen2.5:1.5b` | pre-load validation checks | Retrieved the correct chunk (0.834), but the model emitted no `[Sn]` marker. The answer was withheld as `insufficient_context`. |
| `qwen2.5:3b` | pre-load validation checks | `answered`. All four checks are stated, each cited `[S1]`, and 0 unknown citations were removed. 67 s, including the first model load. |
| `qwen2.5:3b` | what happens to records that fail validation | `answered`. The quarantine table and the 5 % abort rule are cited `[S1]` (chunk similarity 0.531). 0.7 s. |
| `qwen2.5:3b` | company holiday leave policy | `insufficient_context`, no sources and no LLM call. |

Recommendation: use at least a 3B-class instruction model. Models that do not emit `[Sn]` markers
are safe, since their answers are withheld, but they are not useful.
