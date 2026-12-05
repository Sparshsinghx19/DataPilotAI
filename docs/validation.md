# Pipeline validation and execution readiness (Milestone 5)

Structural validity (M3) proves a plan is well formed. It does not prove the plan does what the
user asked, respects cited policies, or that the compiled code behaves as specified. M5 adds an
evidence-driven validation layer between planning/compilation and future execution (M6).

Code: `apps/api/app/validation/` (validator version `VALIDATOR_VERSION`, currently 1.4.0),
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
| Preservation (1.1) | `preserve_values` (stored values of a column must not change) and `preserve_rows` (valid records must not be removed), from requirement or policy text. A cast that changes the type (lossy pairs such as float→decimal/integer called out), `set_null` on conversion failure, or a fill is a value change; a validation/filter/dedupe/`drop_row`/`reject_row` cast is a row removal. Authorized = backed by a satisfied/partly satisfied requirement or policy rule on that column, an accepted decision, or a clarification-built step; a model citation alone authorizes nothing | unauthorized → blocking (`unauthorized_value_change`, `unauthorized_row_rejection`); explicitly requested change to a preserved column → review (`preservation_conflict`); columns inferred from names ("financial values") → review (`preservation_scope_inferred`), never certified on inference alone |
| Unrequested changes (1.1) | conversions and fills nobody asked for, on columns without a preservation rule | review (`untraced_value_change`) |
| Invalidation (1.1) | a satisfied not-null/range/allowed-values rule followed by a later step that changes the column (a `set_null` cast after a not-null check; a cast or fill after a range check) | not-null → violated, others → partially satisfied (`invalidated_by_later_step`) |

### Structured constraints

`Constraint {id, kind, columns, params, text, source, source_ref, modality, extraction, ambiguity}`
with kinds `drop_column, keep_column, prohibited_column, output_columns, rename, cast, filter,
not_null, range, allowed_values, unique, dedupe, trim, fill_missing, failure_policy,
rejected_operation, accepted_operation, preserve_values, preserve_rows, unparsed`. A failure-policy
statement such as "invalid records must be rejected without failing the pipeline" is checked
exactly (`no_fail`): a strict or threshold policy, or a `fail_pipeline` step, violates it.
Partially satisfied mandatory policy rules are review issues (1.1; 1.0 reported nothing). Each is compared with the actual spec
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

## 8. Refinement (validator 1.1.0, 2026-12-03)

Found in manual verification of a sales dataset with a mixed requirement (objective + "improve
data types where appropriate" + six governance notes):

- **Recommendations bypassed.** `intelligence.planning_context` asked recommendations only for
  objective-only text; "types"/"valid" counted as concrete operations, so record-verified
  findings (derived column, text date) were never asked and the model guessed. Now broad
  improvement language (`clarify.broad_improvement`) also asks them; a recommendation whose
  operations the requirement or a mandatory policy already states is not asked
  (`clarify.stated_operations`), so a mandatory rule cannot be "rejected" as optional.
- **Unrequested consequential steps.** The model added float→decimal casts with `set_null` and an
  extra not-null rejection. `app/pipelines/authorization.py` screens structurally valid model
  drafts: conversions, fills and row removals on source columns that no requirement, instruction,
  answer, policy text, accepted decision or baseline step mentions are withheld and reported as
  `unrequested_step_withheld` warnings (string casts needed by a kept comparison stay). Matching
  is lenient by design; M5 checks precisely.
- **Validator gaps.** Extraction missed "must not contain null values", "greater than or equal to
  zero", "must be retained", "rejected without failing" and every preservation statement; the
  observed plan failed only on `no_executable_target`. 1.1.0 adds the rows above. Re-validated,
  the observed plan fails with `unauthorized_value_change`, `unauthorized_row_rejection` and
  `no_executable_target` (float→decimal is still unsupported in compiler 1.2.1; it is reported
  with reasons and never approximated). The re-planned version is `review_required` (only the
  inferred "financial" scope needs confirmation), compiles for pandas and SQL.
- **Fixed alongside:** validating a version with accepted decisions crashed (the trace stores
  step ids); a column-less duplicate cast from clarification summaries; citations of model steps
  removed by deterministic merging made a plan invalid; duplicate React keys for several
  citations of one policy source on a step (one badge per source, all requirements kept).

Evaluation after the refinement (qwen3.5:4b, 2026-12-03): `evals.validation` unchanged (dev 8/8,
holdout 12/12, 0 false approvals/rejections, tamper 5/5). `evals.pipeline_planning --suite all`
21/24, outcome accuracy 1.0, structural validity 1.0, 0 M5 false approvals. The 3 failures
(`complex_wide_schema`, `policy_conflict`, `ho_standardise_dates`) fail identically with the guard
disabled (model output: filter instead of validation, cast to timestamp). The 2 M5 false
rejections (`revision_policy_weakening`, `prompt_injection`) reproduce on the previous commit.
A first run exposed guard over-withholding (plurals such as "quantities"/"salaries", value-list
filters without a column name); fixed generically (`_singular`, `_stated_values`, `-ies` plurals
in `extract.mentions`).

## 9. M6 changes (validator 1.2.0 and 1.2.1, 2026-12-03)

- **1.2.0.** Synthetic pandas runs execute in the M6 sandbox
  ([execution.md §4](execution.md)). The Docker runner is used when available, and the dev/test
  `process` sandbox otherwise. Without a sandbox, the run is reported as `unavailable` and is
  never passed. The isolation used is recorded in each run's `detail`.
- **1.2.0.** Every issue carries a `fingerprint`, and a `resolvable` flag for the allowlisted
  review codes (`RESOLVABLE`). Recorded reviewer resolutions downgrade the matching finding to
  `info` and are part of the policy-context hash.
- **1.2.1.** Recommendation decision summaries are excluded from requirement extraction:
  `services.validation.clarification_texts` drops "Rejected: …" choices. The planner's
  authorization scope also ignores "Accepted: …" and "Rejected: …" summaries
  (`clarify.is_decision_summary`). Decisions are enforced only through directives: rejected
  operations, drops and protected accepted steps. Without this, a rejected
  "Enforce Discount between 0 and 1" became a required range rule. The live M6 Scenario A run
  found the defect, and regression tests replay that plan.

- **1.2.2.** Constraint identity. Each extracted text used to restart its numbering, so every
  clarification answer's first constraint was `REQ-1` too. The Pipeline Builder then showed
  duplicate React keys. Verdicts were unaffected, because coverage is computed per constraint,
  but report identities and issue paths collided. Now each text gets its own namespace:
  - `REQ-n` for the requirement;
  - `INS<k>-n` and `CLR<k>-n` for the k-th revision instruction and clarification;
  - `POL-<source>-<k>R-n` and `POL-<source>-<k>E-n` for a cited policy's requirement and excerpt;
  - `POL-P<k>-n` for policy notes;
  - `DEC-…` for decisions.

  `engine.unique_ids` adds a deterministic `~n` suffix to any repeat that remains. Provenance
  stays in `source`, `source_ref` and `text`. The fingerprints of resolvable findings do not
  use constraint ids, so recorded review resolutions still apply. The version bump makes older
  reports stale and invalidates approvals bound to 1.2.1. The UI renders older reports with
  repeated ids without key collisions and marks the repeats.
  `impact.actual_results` now refers to execution results instead of a milestone.

- **1.3.0.** Historical and revision-aware checks, found by re-validating a stored spec 1.0
  pipeline. All rules are generic; none names a dataset or column.
  - Imperative not-null checks are extracted: "Validate/check/ensure/verify that A, B and C are
    not null / non-null / populated / have no missing values". A run failure tied to the check
    in the same sentence or the next sentence ("Fail the pipeline if this validation fails",
    "otherwise fail the run") sets `action: fail`. A percentage is the failure policy, never
    this. With `action: fail`, a `reject_row` check is `violated`
    (`incorrect_failure_behaviour`).
  - "Preserve all other values" (`scope: remaining`) resolves to every input column except
    columns that a requirement, decision or policy explicitly changes or removes, and columns
    an accepted decision step changes (`engine.resolve_remaining`). Each resolved column is
    checked like a named one, and unrequested removal violates it. Preservation never
    authorizes a change. If any requested change names no column, the rule stays ambiguous
    (review).
  - `preserve_steps`: "Preserve/keep the existing X and Y steps exactly". The current steps of
    those operations are compared with the earlier immutable version (the constraint baseline):
    parameters, columns (order-free, except `select_columns`), failure behaviour and relative
    order. A dedupe subset that names every available column equals `subset: null`. Any
    difference is `violated` (`preserved_step_changed`). Without an earlier version it is
    `not_verifiable`.
  - "Do not introduce, remove or modify any other transformations" in a revision freezes every
    operation that the instruction does not name.
  - `step_order`: "Place X after/before Y and Z".
  - Only the instruction that produced the version under validation (`revision_instruction`)
    can refer to "the existing steps". Older instructions referred to earlier baselines.
  - The failure-policy summary of spec 1.0 shows the recorded ratio. Its permitted count and
    trigger mirror the runtime comparison exactly (`rejected / rows > max_ratio`;
    `quality.legacy_rejection_limit`). Spec 1.0 documents, hashes and runtime semantics are
    unchanged, and spec 1.1 reject-and-continue still has no limit.

  Re-validating the stored historical pipeline: version 1 still fails, because it did not
  remove the column. Version 2 reaches `ready_for_approval` with 35/35 rules satisfied (it had
  4 review findings under 1.2.2).

The evaluation was re-run after 1.2.1 on `evals.validation`:
- 12/12 outcomes correct;
- no false approvals or rejections;
- 5/5 tamper mutations detected;
- 0 model calls.

The same results held after 1.2.2 and after 1.3.0.

## 10. Validator 1.4.0 (M7 refinement, 2026-12-05)

Found by validating a real plan (`sales_quality_test_output_pipeline` v1, spec hash
`8e39b41fa2e1`). Under 1.3.0 two instructions were `not_parsed`:

* REQ-2: "Reject individual records containing invalid or unparseable Sale_Date values."
* REQ-4: "Do not perform any additional transformations, imputation, filtering or
  deduplication."

Validator 1.4.0 adds three constraint kinds. All of them are generic: none names a dataset or a
column.

* **`cast_on_error`.** A statement about what happens to values a conversion cannot convert. It
  can come from a separate sentence ("reject records containing invalid X values", "set
  unparseable X values to null", "fail the pipeline if any X is invalid") or from the cast
  sentence itself ("convert X to date, rejecting rows that cannot be parsed").
  * Only the cast step's own `on_error` counts. A cast with `set_null` or `fail_pipeline` does
    not satisfy a requested `reject_row`: the result is `violated`
    (`incorrect_failure_behaviour`, blocking).
  * When no step converts the column, the plan never decides which values are invalid. The
    result is `not_verifiable`, never satisfied, even under a reject-and-continue failure
    policy. The pipeline-level policy only decides whether a run with rejections succeeds.
* **`prohibited_operation`.** Negated operations ("do not / never / without / avoid"), mapped to
  operations: imputation → `handle_missing`, filtering → `filter_rows`, deduplication →
  `remove_duplicates`, trimming and renaming. "No additional/other/unrequested
  transformations" (`others`) requires every step to be backed by a requirement, decision or
  policy. Those are the `traced` and `authorized` sets the engine builds before preservation
  rules are checked.
  * A `select_columns` step that keeps every column in order changes nothing. Its redundancy
    is still reported as `redundant_step`.
  * A satisfied `drop_column` or `prohibited_column` rule authorizes removing exactly those
    columns.
  * A prohibited or unbacked step is `violated` (`prohibited_operation_present`).
  * A prohibited operation that another rule explicitly requests is `ambiguous`
    (`conflicting_requirements`, review).
  * Positive rules that the same sentence produced for a prohibited operation are withdrawn.
    "Do not … deduplication" never becomes a dedupe requirement.
  * A revision instruction keeps using `preserve_steps` for "no other changes".
* **`output_name`.** "Save/write/store/export the output as N" is compared with the managed
  output's `dataset_name` or the table name. A mismatch is `violated`
  (`incorrect_output_name`). A destination without a name is `not_verifiable`.

Re-validating the observed plan gives `ready_for_approval`: 18 of 18 rules are satisfied, and the
repeated projection is still reported as a `redundant_step` warning. The same plan without the
repeated projection has no findings.

Tests: `tests/validation/test_invalid_value_rules.py` covers the observed case, `set_null` and
`fail_pipeline` casts, a missing cast under reject-and-continue, four prohibited or unrequested
operations, a conflicting request, a wrong output name, extraction phrasings, and ordinary
sentences that must not become prohibitions. One historical fixture used a placeholder output
name (`out`) that contradicted its own requirement ("output named cleaned_sales_data"). The
fixture now uses the requested name; the assertions are unchanged.

**Compatibility.** The version bump makes every stored report stale. Readiness has to be re-run
before approval. Approvals bind the validator version, so approvals recorded under 1.3.0 are no
longer valid when they are re-checked at submit or by the worker. A schedule bound to one of
them is blocked until a fresh approval is attached and the schedule is resumed explicitly. This
is the established mechanism; nothing is renewed automatically. Stored specifications and
compiled artifacts are unchanged.

The planner also removes provably redundant projections from **new** plans
(`planner.drop_noop_projections`). It removes a `select_columns` step only when the columns it
keeps equal the columns present at that point, in order, following earlier selections and
renames. Protected steps (accepted decisions and clarified choices) are never removed. The
removal is recorded as a `redundant_step_removed` finding. Stored versions are immutable, so an
existing plan with the repeated projection does not need a new version: it validates as ready
with the warning, and the extra step changes no data.
