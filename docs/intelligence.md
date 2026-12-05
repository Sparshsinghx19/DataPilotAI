# DataPilot AI — Data Intelligence and Adaptive Planning (Milestone 4.1)

The intelligence layer investigates a planning source, explains what it finds with graded
evidence, recommends objective-aware transformations, and turns the user's decisions into
deterministic PipelineSpec steps that the planner must represent exactly. It makes **no model
call**: analysis, recommendations, questions, resolution and the coverage check are code.

Code: `apps/api/app/intelligence/` (`models`, `analysis`, `metadata`, `recommend`,
`decisions`), `app/services/intelligence.py` (sampling, cache, planning hand-off),
`app/pipelines/clarify.py` (recommendation questions), `app/pipelines/planner.py` (enforcement
and coverage check). UI: `apps/web/src/components/intelligence/`. Evaluation:
`uv run python -m evals.data_intelligence`.

## 1. Request flow

```
requirement + objective (optional) + source
  → explicit instructions parsed ("remove the X column", "keep/restore X")      decisions
  → intelligence report: dataset (record-level, cached) | schema-only (metadata) analysis
  → objective resolved (explicit > inferred > general_cleaning) → recommendations
  → objective-only requirement (no concrete operation)? → clarification_required with
      evidence-backed decision questions (0 model calls)
  → answers → Resolution (accepted steps, drops, retained columns, rejected operations)
  → deterministic plan (answers decide everything) | LLM plan (other intent, free text)
  → decisions.enforce (unambiguous corrections) → M3 validator → decisions.verify (coverage)
  → immutable version (decisions + intelligence provenance in planning) → M4 compiler
```

Recommendations are asked when the requirement is objective-only ("Prepare this dataset for
sales analysis") or alongside the broad M3.1 questions (`keep_columns`, `cleaning`). Concrete
requirements are planned directly; recommendations are then only summarised in the trace,
never applied.

## 2. Analysis (uploaded datasets)

Runs inside DataPilot on the authorised file (`ObjectStorage.open_local`) in a worker thread,
never on the event loop, with at most `INTELLIGENCE_MAX_CONCURRENT` analyses per process.

* **Sampling**: `INTELLIGENCE_MAX_ROWS` (50,000) evenly spaced rows, read in 20,000-row chunks
  (memory: one chunk plus the sample). Raw cell text is kept; pandas' default NA tokens become
  null, matching M1 profiling. M1's full-file statistics (null %, distinct counts, duplicate
  rows) are reused and reported as all-row evidence.
* **Budgets**: `INTELLIGENCE_MAX_COLUMNS`, `INTELLIGENCE_MAX_CHECKS` (candidate checks) and
  `INTELLIGENCE_TIME_BUDGET_SECONDS`. When a budget runs out the remaining phases are skipped and
  listed in `report.incomplete`; `complete=false`. Nothing is claimed for skipped phases.
* **Phases**: per column (constant/near-constant, missing, whitespace padding, case variants,
  ISO/non-ISO dates and timestamps, suspicious years, identifiers/codes, percentages and range
  violations, currency/quantity negatives, 3×IQR outliers) → rows (duplicate rows, co-missing
  pairs) → relationships (identical columns, one-to-one encodings, functional dependencies) →
  composite columns → numeric associations (Pearson |r| ≥ 0.9) and pairwise arithmetic
  relations (+, −, ×, ÷ within 0.005; one relation per column triple).

### Safeguards against misleading claims

* **Composite columns** are found by containment on a 200-row probe (pruning), then verified by
  rebuilding the column exactly from its ordered parts and a consistent non-alphanumeric
  separator (≤ 3 characters) on every analysed row with all values present (≥ 99.5 % exact, ≥ 20
  rows; raw and trimmed variants). Names and cardinality alone never suffice: a column named like
  a combination whose values do not rebuild gets `composite_name_unconfirmed` (informational).
  Rows with nulls are not compared and are counted; separators occurring inside part values are
  disclosed as ambiguous encodings (derivation is still exact).
* **Functional dependencies** need ≥ 20 comparable rows and ≥ 2 rows per determinant value;
  determinants with more than half the rows distinct (identifiers) are skipped, and dependencies
  whose determinant is a composite are not repeated. They are reported as observed, "not a proven
  business rule".
* **Correlation and outlier fences** are `statistical`: advisories only, never a drop/filter.
* **Sampled evidence** is never "high" confidence and always carries "Checked on N of M rows …
  not verified for the remaining rows".

### Evidence grading

`basis`: `record_verified` (checked row by row), `statistical` (association), `metadata`
(declared schema-only statistics) or `name_heuristic` (names only, unverified). `confidence`
(high/medium/low) follows the basis and coverage; the UI shows the basis in words, not
percentages. A recommendation inherits the weakest basis and confidence of its findings.

## 3. Schema-only sources

`metadata.analyze_metadata` observes declared types, nullability and aggregate statistics only:
`rows_analyzed=0`, coverage `metadata`/`names_only`, titles marked "(unverified)", limitations
"no records were inspected". It never produces `record_verified` evidence.

## 4. Recommendations

Deterministic rules per objective (`general_cleaning`, `sales_analysis`, `forecasting`,
`reporting`, `ml_features`, `custom`; target column for ML). Each recommendation states what was
discovered, why it matters for the objective, evidence lines, the action, impact, possible
information loss, approval need, alternatives, schema change, basis and limitations.

| Finding | Recommendation (approval) | Objective differences |
|---|---|---|
| derived composite / duplicate column / constant / mostly-missing | drop column (yes) | reporting: composite lower priority (may be a label); constant low relevance |
| ISO date/timestamp text | cast, reject unparseable (yes); alt: set null | forecasting priority 1 |
| non-ISO dates, case variants, arithmetic consistency | **unsupported**, reason stated | ML: arithmetic is an advisory (derivable feature) |
| missing values | reject to rejected output (yes); alt drop rows | ML: fill median (float) / mode (yes) |
| duplicate rows | remove duplicates (yes) | |
| whitespace padding | trim (no, preselected) | |
| percentage scale / range violations / negatives | validate_range (yes) | general cleaning: only on violations |
| identifier | ML only: exclude (yes) | key for analysis/reporting: nothing |
| target relationships (ML + target) | possible leakage: drop (yes) | |
| correlation, FD, outliers, co-missing, encodings | advisory (ML: encoding drop offered) | |

Options carry code-built `Effect`s (steps and/or dropped columns). Every option of every
recommendation compiles on all four M4 targets (checked by the evaluation).

## 5. Decisions

Recommendation questions (`source: "intelligence"`, `kind: "single"`) offer accept,
alternatives and keep-as-is; the UI adds "decide later". Consequential ones (drop, row removal,
imputation, type change, constraint) have **no preselected answer**; unanswered ones are not
applied. Free text is a modification request passed to the model. Answers can only name options:
effects are stored server-side with the question.

* **Accepted** → steps in a fixed order (trim, cast, missing, dedupe, constraints) and/or drops
  applied as the final `select_columns`; `keep_columns` answers are reduced by accepted drops.
* **Rejected** → the column is retained and the operation (op, column) is forbidden.
* **Explicit instructions** in the requirement or revision instruction ("remove/drop/exclude X",
  "all columns except X", "keep/restore X") are decisions too; row phrases ("drop rows where …",
  "remove whitespace from …") are not. A text that both removes and keeps a column → `422
  conflicting_instructions`; a revision instruction overrides the requirement.
* **Revisions** carry the base version's drops, retained columns and rejected operations.
* **Stale**: a question records the schema fingerprint; answering after the schema changed →
  `409 stale_recommendation`. Contradictory answers (retain X but unselect it) → `422`.
* **Nothing accepted** for an objective-only request → `invalid` with `nothing_accepted`, no
  model call (the model is not asked to invent other changes instead).

### Coverage check

After assembly, `decisions.enforce` corrects unambiguous violations (append/narrow the final
selection, restore a retained column, remove a rejected operation; warnings
`decision_enforced`, `rejected_recommendation_restored`, `rejected_recommendation_removed`), and
`decisions.verify` requires every accepted step with identical parameters in decided order,
dropped columns absent and retained columns present, rejected operations absent. Violations are
`error` findings (`decision_not_represented`, `decision_order_changed`,
`rejected_decision_applied`): the LLM correction loop must fix them or the version is invalid.
`planning.coverage` records the result; `planning.decisions` the provenance of every decision.

### Partially valid date columns (analysis 1.1.0, 2026-12-05)

Before 1.1.0, a text column was a date candidate only when at least 95% of its non-null values
were ISO dates. A date column with 10% invalid values was therefore not reported at all.

Each non-null text value is now classified, and only the counts are kept:

* `valid` (a real ISO-8601 calendar date or timestamp, which is what `cast_types` accepts);
* `invalid_calendar` (ISO-shaped but impossible, such as month 13);
* `other_format` (d/m/y-style values, of which `ambiguous` could be read either day-first or
  month-first);
* `non_date`.

How a column is reported:

* **95% or more ISO-shaped:** unchanged. A `semantic_type` finding with `details.counts` is
  added.
* **At least 50% (and at least 5 values) valid ISO:** a `semantic_type` finding with severity
  `high`, `details.partial = true`, exact counts, percentages and analysis coverage.
  * Confidence is `medium` when the valid share is at least 80%, or when the column name
    suggests a date. Otherwise it is `low`.
  * The name is reported as supporting evidence only, never as proof.
  * The recommendation offers three choices: cast and reject invalid rows, cast and set invalid
    values to null, or keep the column as text. Leaving the question unanswered defers it.
    Nothing is preselected and the dataset is never modified.
* **Mostly d/m/y or mixed formats:** `non_iso_dates`, unsupported for casting.
* **Anything else**, such as mostly non-date text, categories or numeric identifiers like
  `20230101`: not treated as a date.

The invalid values themselves never appear in a report.

On the 1,000-row test file, `Sale_Date` is reported as 900 valid and 100 non-date (10.0%),
medium confidence. The tests are in `tests/intelligence/test_date_detection.py`: clean, partial,
mixed-format and ambiguous dates, name as supporting evidence only, categorical text, numeric
identifiers and mostly invalid text.

`ANALYSIS_VERSION` is 1.1.0. Cached reports carry the version in their key, so every dataset is
re-analysed the next time its intelligence is read. Decisions already recorded in a plan's
planning trace are not changed.

## 6. Privacy, isolation, caching

* Reports hold aggregates only (counts, ratios, names, separators); the API tests check that
  record values never appear in responses.
* Nothing from the analysis is sent to the model. The prompt receives only the user's decisions
  as column names and actions (listed in the context disclosure); `planning.intelligence`
  records `sent_to_model`.
* The cache lives on the workspace-scoped `datasets.intelligence` column (migration 0011),
  keyed by analysis version, budget, file checksum and schema fingerprint; any mismatch
  recomputes. Foreign datasets → 404 for reads, recommendations and planning.
* Analysis failures never block planning: the trace records `available: false` and the reason.

## 7. APIs

`GET /datasets/{id}/intelligence?objective=&target_column=` and `POST
/pipelines/recommendations` (dataset or schema source) return `IntelligenceResponse`
(`objective`, `objective_source`, `target_column`, `recommendations[]`, `report`, `cached`).
`POST /pipelines/plan` accepts `objective` and `target_column`. See api-specification.md §5c.

### Recommendation wording (M4.1 refinement)

A derived-composite drop states only what the evidence establishes: either "in the analysed
rows, X equals a combination of A and B" (record-verified, with exceptions noted) or "the column
names suggest" (hypothesis). The benefit is phrased as reduced redundant information and fewer
chances for the copies to become inconsistent (redundant features for ML) — not "prevents double
counting" — and every such recommendation says the relationship is not proof the column is
unneeded and that downstream use is a business decision. Approval stays mandatory.

## 8. Limitations

* Arithmetic search is pairwise only (no `qty × price × (1 − discount)`); composites up to three
  parts; FD search limited to 60 low/medium-cardinality columns.
* Semantic labels from names plus ranges can be wrong (a money column named `discount` with
  values 0–5 is labelled a 0–100 percentage); such labels are medium confidence and only lead to
  approval-gated suggestions.
* Analysis runs in the API process thread pool (bounded, not separately killable); M6's worker is
  the place for heavier profiling.
* Recommendations are rule-based; no LLM semantic interpretation is used yet. Explicit-instruction
  parsing is deliberately narrow (column drops/keeps).
* Policy compliance of decisions is not checked (M5).

**Capability boundaries (analysis 1.1.0, recorded 2026-12-06).** Only the detectors described in
this document exist, and each is covered by `tests/intelligence/` and
`evals.data_intelligence`. In particular:

* Missing values are the parser's nulls (empty cells and pandas' default NA tokens). Arbitrary
  sentinels such as `-`, `unknown`, `N/A ` with odd spacing, or `999` are not recognised as
  missing.
* Date recognition is ISO-8601 based. d/m/y and mixed formats are reported as `non_iso_dates`
  (not castable); other formats, such as month names or epoch numbers, are not recognised as
  dates.
* Mixed data types within a column are not classified beyond what the date, numeric and
  percentage checks report. There is no general "mixed type" finding.
* Business-specific anomalies (impossible values for a domain, cross-column business rules other
  than the arithmetic and functional-dependency searches) are not detected.

The broader dirty-dataset capability assessment is a separate, exploratory task. It is not
evidence that any detection beyond the list above is supported.
