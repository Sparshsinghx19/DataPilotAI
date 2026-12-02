# Pipeline validation and execution readiness (Milestone 5)

Structural validity (M3) proves a plan is well formed. It does not prove the plan does what the
user asked, respects cited policies, or that the compiled code behaves as specified. M5 adds an
evidence-driven validation layer between planning/compilation and future execution (M6).

Code: `apps/api/app/validation/` (validator version `VALIDATOR_VERSION`, currently 1.0.0),
service `app/services/validation.py`, model `app/models/validation.py` (migration `0012`), UI
`apps/web/src/components/pipelines/validation-workspace.tsx`. No model call is ever made.

## 1. Request flow

```
POST /pipelines/{id}/versions/{v}/validation
  -> spec_for_compilation (workspace-scoped, valid only, spec re-hashed)
  -> cached report with identical bindings?  -> 200 (unless ?refresh=true)
  -> worker thread (bounded semaphore, 503 validation_busy when saturated):
       engine.prepare: analysis + synthetic fixtures + oracle + pandas subprocess + YAML + PySpark
  -> async: PostgreSQL synthetic run (only with VALIDATION_SQL_URL)
  -> worker thread: engine.finish (requirements, policies, semantics, targets, impact, gate)
  -> immutable PipelineValidationReport row -> 201
```

## 2. Layers

| Layer | What it checks | Severity |
|---|---|---|
| Integrity / structural | spec hash, M3 deterministic validation | blocking |
| Requirements | constraints extracted from the requirement, every revision instruction (later ones supersede earlier ones on the same column) and clarification decisions; M4.1 decisions (accepted drops/keeps, rejected operations) via `decisions.verify` | violated → blocking; partially satisfied / ambiguous / not verifiable → review |
| Policies | constraints from cited excerpts (`S#`), policy notes (`P#`) and the baseline's policy-backed steps; modality mandatory / recommendation / exception / ambiguous | mandatory violated → blocking; recommendation → warning; unresolved mandatory → review; requirement-vs-policy conflict → blocking `policy_conflict` |
| Semantic | contradictory filters (`filter_always_false`), validations that reject everything a filter keeps, ineffective/redundant validations, silent information loss (`set_null`), text comparison of dates, failure policy that can never trigger, destructive steps no requirement/decision/policy asks for (`untraced_destructive_step`) | proven → blocking; risk → warning/review |
| Synthetic | compiled code vs an independent oracle on generated fixtures | mismatch → blocking |
| Targets | M4 capability matrix per target | no executable target → blocking |

### Structured constraints

`Constraint {id, kind, columns, params, text, source, source_ref, modality, extraction, ambiguity}`
with kinds `drop_column, keep_column, prohibited_column, output_columns, rename, cast, filter,
not_null, range, allowed_values, unique, dedupe, trim, fill_missing, failure_policy,
rejected_operation, accepted_operation, unparsed`. Each is compared with the actual spec
(`coverage.py`), following renames; status `satisfied | partially_satisfied | violated |
ambiguous | unsupported | not_verifiable`, with plan evidence (step ids, `output`, `quality`) and a
suggested revision instruction. An assumption mentioning an operation never satisfies it.

Extraction is deterministic pattern matching over explicit phrases and schema column names
(`extract.py`). It is deliberately narrow: a sentence that asks for an operation but matches no
pattern becomes `unparsed` → `not_verifiable` → review. Inferences are labelled (e.g. "column
inferred: the only date-like column"; "after X" means `>`, "on or after/since/from" means `>=`).
No LLM is used for extraction in this version; candidate interpretations are never presented as
business truth.

## 3. Synthetic testing and isolation

`synthetic.generate` builds fixtures from the schema and steps: a valid row satisfying every
filter/validation, nulls per column, malformed values for typed/cast columns, padded and hostile
strings (`x,"y"';DROP é漢`), range and filter boundary values (bound −1/0/+1), disallowed values,
duplicates, a multi-violation record, an empty input, an all-invalid input and, for threshold
policies, inputs exactly at and one above the rejection limit (100 rows). At most 200 rows.

`oracle.py` is an independent reference interpreter of docs/compiler.md (it imports nothing from
`app.compiler`). It computes expected output rows and values, rejected rows and steps, filtering
and deduplication counts, failure, status and warnings. Plans it cannot model are reported as
not verifiable rather than passed.

Execution: the deterministic compiler (never an LLM) builds the pandas package in memory (never
stored or downloadable; the review guard is not set so semantics can be observed); it runs in a
fresh temporary directory with `python -I`, an empty environment (no credentials/proxies), a
30 s timeout, POSIX RLIMIT_AS/CPU/FSIZE where available, no network destination (plans with a
Postgres destination are not executed). PostgreSQL runs only when `VALIDATION_SQL_URL` points to
an isolated, disposable database: each fixture uses a throwaway schema with `statement_timeout`
20 s, dropped afterwards. Without it, SQL is reported `unavailable`. PySpark is `compile_only`
(AST-parsed). YAML is checked for exact round-trip of steps, parameters and quality.

Cross-target: pandas and SQL are each compared with the same oracle (output multiset, rejected
rows/steps, counts, status, warnings). Legitimate differences (float text formatting, SQL row
order) are normalised, never treated as failures.

## 4. Impact assessment

Columns removed/added/renamed/retyped (verified), constraints introduced, potential rejection
(M1 null percentages give a labelled `profile_estimate`; otherwise unknown), intentional
filtering/deduplication, information loss (fills, `set_null`, removed columns), the configured
failure policy with exact limits, unsupported M4.1 recommendations, target compatibility and
unresolved assumptions. Schema-only sources state that no record-level evidence exists. Actual
results: not available until M6.

## 5. Readiness gate

| Outcome | When |
|---|---|
| `validation_failed` | any blocking issue, or the version is not valid |
| `unsupported` | no target can compile the plan |
| `insufficient_evidence` | no executable target (pandas or SQL) was tested successfully |
| `review_required` | no blocking issue, but review items (`requires_review` flag, unverifiable or ambiguous requirements, unresolved mandatory policies, untraced destructive steps, partial coverage) |
| `ready_for_approval` | everything else |

`checks` separates `structurally_valid`, `requirements_satisfied`, `policy_checks_passed`,
`semantic_checks_passed`, `synthetic_tests_passed`, `ready_for_human_approval`. Readiness is not
approval: human approval and real-data execution are M6.

### Binding and staleness

Each report stores `spec_hash`, `validator_version`, `compiler_version` and `policy_context_hash`
(sha256 of the cited references, policy notes and quality section). `GET .../validation` compares
them with the current state; any difference → `stale: true`, `ready: false`, with reasons. A
stale report is never reused by `POST` (a new bound report is computed). The report lists the
version's stored artifacts and whether each is covered (same spec hash and current compiler).
M6 must require a non-stale `ready_for_approval` report whose bindings match the artifact it
executes.

## 6. Evaluation (2026-12-03)

`uv run python -m evals.validation [--suite dev|holdout|all] [--sql]` (labelled plans, no model):
DEV 8 cases (built with the validator); HOLDOUT 12 cases written afterwards. First holdout run:
10/12 outcomes correct, 0 false approvals, 2 false rejections — a clause-segmentation bug
("sku must appear only once and quantity must never be negative" attributed the range to sku).
After the fix: 12/12 (no longer independent evidence). Synthetic sensitivity: 5/5 deliberate
code mutations detected. 0 model calls; ≤ 3 s per case including subprocess runs.

`uv run python -m evals.pipeline_planning --suite all` now also records the M5 verdict on each
real model plan (qwen3.5:4b, local Ollama): 24 cases, 17 valid plans judged, 0 false approvals.
The held-out "standardise to dates" plan was cast to timestamp again and M5 rejected it
(`incorrect_type`); the EU/date-boundary plan was correct in this run and was marked ready. Two
plans the eval's lenient checks accept were rejected by M5 for stricter reasons (a key-subset
deduplication where exact-row deduplication was asked; a revision replacing a policy-mandated
range with a not-null check). Five development-suite disagreements in the first run exposed
extraction bugs (key-based dedupe, "where X is negative", comma lists, "and rows with"), which
were fixed before the second run.

Live HTTP run (real PostgreSQL, storage, qwen3.5:4b) exposed one **false approval** before
release: the model filtered `amount > 0` before validating `amount >= 0` (and cited the policy
for both), silently dropping zero amounts and leaving the requested rejection nothing to reject;
M5 said ready. Fixed generically (`validation_preempted_by_filter` in coverage,
`ineffective_validation` in semantics; "reject rows with a missing X" satisfied by a silent
`drop_row` is now partially satisfied) with regression tests; the same live plan is now
`review_required`. All evaluation numbers above were re-run after the fix without change.

These are small, synthetic case sets; they show the mechanisms work on the cases tried, not a
general accuracy.

## 7. Limitations

- Extraction covers explicit phrasings only; free-form intent is reported as not verifiable.
- Policy compliance covers only cited excerpts and policy notes, never an organisation, a
  regulation or a corpus.
- Synthetic fixtures are small and the oracle models canonical value forms only.
- Analysis and pandas runs use worker threads/subprocesses of the API host (bounded, not a
  container); M6's sandbox is the execution boundary for real data.
- Conflicts between instructions in different versions resolve to the latest instruction;
  contradictions within one instruction block readiness.
