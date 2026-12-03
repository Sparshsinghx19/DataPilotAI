# DataPilot AI — Pipeline Specification (v1)

Status: **models and planning validation implemented (M3)** in `apps/api/app/pipelines/`
(`spec.py`, `validation.py`). The compiler (M4), advanced validation (M5) and execution (M6) are
not implemented yet. This document is the contract those implementations must follow.

## 1. Principles

1. A pipeline is **data, not code**: a declarative `PipelineSpec` document.
2. The LLM may only *propose* a spec. The backend validates it and a deterministic
   compiler turns it into SQL / Python / YAML.
3. Every transformation is an **allowlisted operation** with a typed parameter schema.
   Unknown operation types are rejected. There is **no** operation that runs arbitrary
   Python, shell commands, or free-form SQL.
4. Identifiers (column names, table names) are validated and always quoted by the
   compiler; values are bound as parameters, never interpolated.
5. Specs are immutable once stored; edits create a new version. Approval and execution
   reference a specific version hash.

## 2. Document structure

```yaml
spec_version: "1.0"               # version of this specification format
metadata:
  name: clean_customer_transactions
  description: Deduplicate transactions, handle missing customer IDs, validate amounts, load to Postgres.
  owner: data-eng@example.com
  tags: [transactions, cleaning]
  source_requirement: "Build a pipeline that reads customer transaction CSV files, ..."
  generated_by: llm               # llm | user
source:
  type: csv
  dataset_id: 6f1c...             # registered dataset (Milestone 1); never a raw path
  options:
    delimiter: ","
    header: true
    encoding: utf-8
schema:                           # expected input schema (from the dataset profile)
  columns:
    - { name: transaction_id, type: string,  nullable: false }
    - { name: customer_id,    type: string,  nullable: true }
    - { name: amount,         type: decimal, nullable: true }
    - { name: transaction_ts, type: timestamp, nullable: true }
steps:
  - id: dedupe
    op: remove_duplicates
    params: { subset: [transaction_id], keep: first }
  - id: fill_customer
    op: handle_missing
    params: { columns: [customer_id], strategy: fill_constant, value: "UNKNOWN" }
  - id: cast_amount
    op: cast_types
    params: { casts: { amount: decimal }, on_error: reject_row }
  - id: amount_range
    op: validate_range
    params: { column: amount, min: 0, max: 1000000, inclusive: true, on_failure: reject_row }
  - id: require_ids
    op: validate_not_null
    params: { columns: [transaction_id], on_failure: fail_pipeline }
  - id: keep_columns
    op: select_columns
    params: { columns: [transaction_id, customer_id, amount, transaction_ts] }
output:
  type: postgres
  connection_id: analytics_warehouse    # approved destination registered by an admin
  table: clean_transactions
  schema: public
  mode: append                          # append | replace | fail_if_exists
quality:                                # spec 1.1 (see §3.6)
  failure_policy: reject_and_fail_above_threshold
  rejection_threshold_percent: 5        # fail if more than 5% of rows are rejected
  rejected_rows_output: true            # keep rejected rows + reasons for review
execution:
  engine: pandas                        # pandas (M6) | pyspark (later)
  timeout_seconds: 600
  memory_mb: 1024
  cpu: 1.0
```

## 3. Sections

### 3.1 `metadata`
| Field | Type | Rules |
|-------|------|-------|
| `name` | string | `^[a-z][a-z0-9_]{2,63}$`, unique per project |
| `description` | string | ≤ 2,000 chars |
| `owner` | string | optional |
| `tags` | list[string] | ≤ 20 |
| `source_requirement` | string | original NL request, stored for traceability; treated as untrusted text |
| `generated_by` | `llm` \| `user` | |

### 3.2 `source` (input)
| `type` | Fields | Notes |
|--------|--------|-------|
| `csv` | `dataset_id`, `options.delimiter` (`,` `;` `\t` `\|`), `options.header`, `options.encoding` (`utf-8`, `latin-1`) | Only registered datasets; the worker mounts the file read-only |
| `schema_only` | `schema_name`, `origin` (`manual` \| `metadata_file`) | Planned from metadata only (§3.9): no dataset id, no location, no records. Validator emits the warning `schema_only_source`. Code generation, preview and execution must resolve input via `bound_dataset_id(spec)`, which raises `SourceBindingError` for this type, so a schema-only plan has to be bound to a registered dataset with a matching schema first (M4 compiles schema-only plans into packages that declare `binding_required`; the user binds matching data at run time on their own infrastructure. Managed execution binds a compatible registered dataset at approval time, see `docs/execution.md`) |

Future: `parquet`, `postgres_table` (approved connection, read-only).

### 3.3 `schema` (expected input)
`columns[]`: `name` (`^[A-Za-z_][A-Za-z0-9_ ]{0,127}$`), `type`, `nullable`.
Supported types: `string`, `integer`, `decimal`, `float`, `boolean`, `date`, `timestamp`.
The schema must match the dataset's profiled schema, or the schema-only source it was planned
from (validator checks drift: `schema_mismatch`, `dataset_mismatch`, `source_mismatch`).

### 3.4 `steps` (transformations)
Ordered list. Each step: `id` (unique, `^[a-z][a-z0-9_]{0,63}$`), `op` (allowlisted),
`params` (validated against that op's schema), optional `description`.

### 3.5 `output` (destination)
| `type` | Fields | Notes |
|--------|--------|-------|
| `postgres` | `connection_id`, `schema`, `table`, `mode` | Connection must be in the admin-managed allowlist; credentials resolved by the worker, never in the spec |

| `managed_dataset` | `dataset_name` (`^[A-Za-z0-9][A-Za-z0-9 _.-]{0,119}$`), `format: csv` | Implemented in M3: the result becomes a new dataset in the same workspace's managed storage. The planner's default when the requirement names no destination (recorded as an assumption) |

`postgres` connection ids must be listed in `PIPELINE_DESTINATION_CONNECTIONS` (admin-managed);
anything else is the validation error `destination_not_registered`. The model is never allowed
to invent a destination.

Future: `parquet_file` to managed storage.

### 3.6 `quality` — data quality and failure policy

**Spec 1.1** (written by the planner since the M4.1 refinement):

```yaml
quality:
  failure_policy: reject_and_warn        # reject_and_continue | reject_and_warn |
                                         # reject_and_fail_above_threshold | strict
  rejection_threshold_percent: 2.5       # warn/fail modes only; 0-100, at most two decimals
  rejected_rows_output: true
```

Two separate concepts:

- **Row-level validation** is decided by each step: `on_failure: reject_row` (and
  `cast_types.on_error: reject_row`) rejects the record (removed from the flow, written to the
  rejected output); `set_null` corrects a cast; `fail_pipeline` stops the run. An invalid record
  is never kept because of a pipeline-level setting.
- **Pipeline-level failure policy** only decides whether the run as a whole succeeds, succeeds
  with a machine-readable warning, or fails, from the number of distinct rejected input records.

| Policy | Behaviour |
|---|---|
| `reject_and_continue` (default for new plans) | Reject invalid rows, process the rest; no percentage limit. Counts and reasons are reported. |
| `reject_and_warn` | As above; above the threshold the run completes with status `succeeded_with_warnings` and a `rejection_threshold_exceeded` warning. Never fails because of the threshold. |
| `reject_and_fail_above_threshold` | Above the threshold the run fails (step `quality`); nothing is published; counts by step/reason are kept as diagnostics. |
| `strict` | Any rejected record fails the run. Filtering (`filter_rows`, `handle_missing drop_row`) and deduplication (`remove_duplicates`) are intentional removals, never violations. |

**Exact counts.** Thresholds are integer basis points (0.01 %): `bp = percent × 100`. The
largest permitted rejected count is `floor(rows_read × bp / 10000)` (rounded down: a fractional
allowance never permits an extra record) and the threshold is exceeded when
`rows_rejected × 10000 > rows_read × bp`. Example: 1,000 rows at 5 % → 50 permitted; 51
triggers the warning (warn) or failure (fail). 2.5 % of 999 rows → 24. 0 % → the first
rejection triggers; 100 % → cannot be exceeded. The API, the UI (`src/lib/quality.ts`) and every
compiled runtime use the same integer formula on the **actual** row count of each run; the
Pipeline Builder's counts for a registered dataset use its profiled row count and are
recalculated at runtime; schema-only sources show the percentage only.

**Counting.** Each input record is rejected at most once (it leaves the flow at the first
rejecting step, whatever else it violates). Filtered and deduplicated rows are counted
separately (`rows_filtered`, `rows_deduplicated`).

**Empty results.** Zero input rows (`empty_input`), every row rejected (`all_rows_rejected`) or
nothing left after filtering/deduplication (`empty_output`) always produce a warning (status
`succeeded_with_warnings`) unless the policy fails the run.

**Precedence.** (1) An operation-level `fail_pipeline` always stops the run at that step under
every policy. (2) The pipeline policy is evaluated once, after all steps and before any output is
written. (3) A policy-backed failure policy — a policy reference whose `applied_in_steps`
contains the reserved id `quality` (reserved as a step id in 1.1) — is a floor: a more permissive
user selection, revision or policy-only change never replaces it (`failure_policy_kept_stricter`
warning); strictness order: `strict` > `reject_and_fail_above_threshold` (lower threshold is
stricter) > `reject_and_warn` > `reject_and_continue`. A model-proposed policy without such a
citation is ignored (`failure_policy_not_policy_backed`).

**Spec 1.0 (historical).** `quality: {max_rejected_ratio: 0.05, rejected_rows_output: true}`;
the run fails when `rows_read > 0 and rows_rejected / rows_read > max_ratio`. A document without
`spec_version` is 1.0. Historical versions keep their stored bytes, hash and behaviour; a model
revision of a 1.0 version keeps its quality section (and spec 1.0) unless a policy is selected
explicitly — there is no silent migration to reject-and-continue.

**Versions.** The policy is part of the immutable spec (and its hash). Revisions keep it unless
`failure_policy` is sent; `POST /pipelines/{id}/versions` with only `failure_policy` creates a new
version deterministically (no model call, steps/decisions/citations/review flag unchanged).

### 3.7 `execution`
`engine` (`pandas`), `timeout_seconds` (1–3600), `memory_mb` (128–8192), `cpu` (0.25–4).
Platform-enforced maxima override spec values.

### 3.8 Planning sections (M3)

| Field | Type | Rules |
|-------|------|-------|
| `policy_references[]` | `source_id`, `origin`, `document_id`, `document_name`, `chunk_id`, `page_number`, `section`, `excerpt`, `requirement`, `applied_in_steps[]` | Built **server-side** from the sources actually given to the model; the model only says which source states which requirement and which steps implement it. `origin: "document"` (`S1`…): a retrieved chunk of an indexed workspace document, with `document_id`/`chunk_id`. `origin: "provided"` (`P1`…): a sanitized policy note from the request; `document_name` is the note title and both ids are null (enforced by the model). Citing a source that was not given is `invalid_citation`; `applied_in_steps` must name existing steps (`invalid_policy_step`); the same source cited twice for the same requirement is the warning `duplicate_policy_reference`. One source may back several requirements |
| `assumptions[]` | ≤ 20 × 500 chars | Planner/AI assumptions — explicitly **not** policy |
| `warnings[]` | ≤ 20 × 500 chars | e.g. an unregistered destination was requested |

`metadata.source_requirement`, `source`, `schema` and `execution` are filled deterministically by
the planner from the request and the dataset profile, never from model output. Dataset profile
types map to spec types as `integer→integer`, `float→float`, `boolean→boolean`,
`datetime→timestamp`, otherwise `string`. Datasets whose column names do not match the column
pattern cannot be planned yet (`422 unsupported_column_names`).

Revisions add the warnings `revision_changed_step` / `revision_removed_step` for every step id
whose `op`/`params` changed or which disappeared relative to the previous valid version. The
validator cannot judge semantic policy compliance, so these make silent regressions (for example
a policy-required bound dropped by the model) visible to the reviewer. Live testing with a 3B
model produced exactly such a regression; it is now flagged.

**Revision integrity (M3 readiness gate).** A revision is checked against a *baseline*: the most
recent version up to its base that is `valid` and not awaiting review (so an invalid or flagged
intermediate version cannot become the new baseline). The baseline's policy-backed steps (steps
named in `policy_references[].applied_in_steps`) are sent to the model as
`<mandatory_constraints>`. After generation, `constraint_regressions` compares strength
deterministically and conservatively: `validate_range` bounds may only tighten (and an exclusive
bound stays exclusive); `validate_not_null` columns must stay covered (a `drop_row` fill also
counts; `fill_constant` does not); `validate_unique` key sets may only shrink;
`validate_allowed_values` sets may only shrink; `remove_duplicates` keys may not be dropped; any
`on_failure` may go from `reject_row` to `fail_pipeline` but not back; filters and transformations
must be identical. A weakened or missing constraint is an error (`policy_constraint_weakened`)
on the first pass, which triggers **one** correction. If the model keeps it (typically because
the user asked to relax it), the version is stored `valid` with the finding downgraded to a
warning and `requires_review = true`; the flag persists through later revisions until the
constraint is restored, and M6 approval must refuse flagged versions until a reviewer clears
them. This compares constraint strength only. It does **not** establish policy compliance:
neither Pydantic validation nor citations prove a plan satisfies a policy (M5).

### 3.10 Clarification-first planning (M3.1)

Before any inference the planner checks the requirement against the schema
(`app/pipelines/clarify.py`) and asks instead of guessing when it:

| Detected | Question (`id`, kind) | Suggested | Resolved by code to |
|----------|-----------------------|-----------|---------------------|
| a column subset without named columns ("relevant/important columns", "unnecessary fields") | `keep_columns`, multi over all columns | all columns (M4.1: nothing preselected for removal; apparently derived columns are flagged and asked as separate recommendations) | final `select_columns` (follows model renames) |
| "clean"/"tidy" without any concrete operation | `cleaning`, multi: exact-duplicate removal, trim text columns, drop missing (nullable columns), cast date-like text to date, reject negatives | dedupe + trim only (no business rules) | `remove_duplicates`, `trim_whitespace`, `handle_missing drop_row`, `cast_types`, `validate_range min 0` |
| "bad/invalid values" without a rule | `bad_values`, multi: missing, negative (for the named or numeric columns) | none | `validate_not_null`, `validate_range min 0` |
| a column-like name (`snake_case`, `` `quoted` ``) absent from the schema (output names after "to/as/into/named" and operation names are ignored) | `column_<name>`, single over close matches | none | a note to the model naming the chosen column |

Free text in any answer goes to the model inside `<clarifications>` (fenced, untrusted). Model
steps that duplicate or are covered by the answered steps are dropped. If the answers fully
determine the plan, no policy source applies and the requirement has no other intent, the plan is
assembled without a model call. Validation is unchanged: answered plans pass the same
deterministic validator as any other.

### 3.11 Evidence-backed recommendations and decisions (M4.1)

Objective-only requirements, and the broad questions above, add `source: "intelligence"`
questions from the data intelligence layer ([intelligence.md](intelligence.md)): one per
supported recommendation, with accept/alternative/keep-as-is options whose effects are built by
code. Consequential changes are never preselected; unanswered ones are not applied. Accepted
steps, drops, retained columns, rejected operations and explicit "remove/keep column X"
instructions are enforced and verified against the final spec (coverage check) before a version
is stored; rejected operations stay forbidden in later revisions.

### 3.9 Planning sources without raw data (M3, privacy-first planning)

A plan never needs records. It can start from either:

1. a **registered dataset** (uploaded CSV, profiled server-side), or
2. a **schema-only source** in the request (`schema_source`): a manually defined schema or a
   `datapilot.schema.v1` metadata file:

```json
{
  "format": "datapilot.schema.v1",
  "name": "payments_export",
  "origin": "metadata_file",
  "description": "optional, ≤ 500 chars",
  "row_count": 250000,
  "columns": [
    {"name": "payment_id", "type": "string", "nullable": false, "stats": {"distinct_count": 249100}},
    {"name": "amount", "type": "decimal", "nullable": false, "stats": {"min": -120.0, "max": 50000.0, "mean": 112.3}},
    {"name": "created", "type": "date", "stats": {"min": "2024-01-01", "max": "2026-11-27"}},
    {"name": "currency", "type": "string", "description": "ISO 4217 code", "stats": {"null_pct": 0.4}}
  ]
}
```

Strict validation (`app/pipelines/sources.py`): unknown fields are **rejected** (so
`sample_values`, `rows` or `password` cannot slip in); 1–500 unique column names matching the
spec pattern; spec types only; `stats` holds aggregates only: `null_pct` 0–100,
`distinct_count` ≥ 0, `min`/`max`/`mean` for numeric columns (numbers) and `min`/`max` for
date/timestamp columns (ISO-8601). `min`/`max` on string/boolean columns would be raw values and
are rejected. The web UI reads the file in the browser (≤ 1 MB) and sends only the parsed JSON.

**Policy notes** (`policy_notes`, ≤ 5, title ≤ 120, text ≤ 2000, total ≤
`PIPELINE_POLICY_MAX_CHARS`) let a team supply policy text without uploading documents. They are
NFKC-normalised, stripped of control/format characters, fenced like retrieved excerpts and cited
as `P1`…; they are stored on the version (`policy_notes`) and reused by revisions unless replaced.

**Credentials.** Typed planning text (requirement, revision instruction, policy notes, schema
descriptions) that matches a credential pattern (private key, AWS key, URI with password,
`password=`/`api_key:`-style assignments, bearer/API tokens, JWTs) is rejected with
`422 possible_credential` before any model call; the value is never echoed. Retrieved document
excerpts and the previous plan in revision prompts are redacted (`[redacted credential]`) before
they reach the prompt or a stored citation; the count is recorded as
`planning.redacted_credentials`. Pattern matching is best effort, not a guarantee.

**Exact context.** `POST /pipelines/context-preview` with a `requirement` runs the same policy
gathering and the same prompt builder (`build_messages`) as planning and returns the exact
`messages` and `prompt_sha256`; a plan with the same input and index state records the same
`planning.prompt_sha256` (verified live). Every model call records a manifest
(`planning.calls[].messages[]`: role, chars, sha256 and which data blocks it carried:
`requirement`, `dataset`, `policy_sources`, `previous_plan`, `mandatory_constraints`,
`validator_feedback`), so revisions (previous plan + mandatory constraints) and corrections
(the model's previous output + validator feedback) are visible per call.
`GET /pipelines/planning-provider` discloses the provider, model and endpoint scope (`local`,
`private`, or `external` with its hostname) before inference; the UI shows it above *Generate*.

**What the model receives** (recorded per version as `planning.llm_context`, and previewable with
`POST /pipelines/context-preview` before planning): source name and kind, row count, per column
name/type/nullability plus any supplied aggregates (`null_pct`, `distinct`, `min`, `max`, `mean`,
`description`), the requirement, the operation catalogue, policy notes and up to
`PIPELINE_POLICY_MAX_CHARS` of retrieved excerpts. **Never sent**: raw records, sample values,
file contents, credentials or connection secrets. Registered datasets contribute only their
profiled schema, null percentages and distinct counts (sample values are not read).

## 4. Supported operations (allowlist v1)

| `op` | Params | Behaviour |
|------|--------|-----------|
| `read_csv` | implicit from `source` | Load input; enforce declared schema (not a step) |
| `select_columns` | `columns: list[str]` (non-empty, existing) | Keep only listed columns, in order |
| `rename_columns` | `mapping: dict[str,str]` | Rename; targets must not collide |
| `remove_duplicates` | `subset: list[str] \| null`, `keep: first\|last` | Drop duplicate rows by subset (all columns if null) |
| `handle_missing` | `columns: list[str]`, `strategy: drop_row\|fill_constant\|fill_mean\|fill_median\|fill_mode`, `value` (required for `fill_constant`, type-compatible) | Mean/median only for numeric columns |
| `cast_types` | `casts: dict[str, type]`, `on_error: reject_row\|fail_pipeline\|set_null` | Type conversion with explicit failure handling |
| `trim_whitespace` | `columns: list[str]` | String columns only |
| `filter_rows` | `conditions: list[{column, operator, value}]`, `combine: and\|or` | Operators: `eq ne gt gte lt lte in not_in is_null not_null`; values are bound parameters |
| `validate_not_null` | `columns`, `on_failure: reject_row\|fail_pipeline` | |
| `validate_range` | `column`, `min`, `max`, `inclusive`, `on_failure` | Numeric/date columns |
| `validate_unique` | `columns`, `on_failure` | |
| `validate_allowed_values` | `column`, `values: list`, `on_failure` | |
| `write_postgres` | implicit from `output` | Write via approved connection, batched, transactional (not a step) |

Implementation: one Pydantic model per operation, combined in a discriminated union on `op`
(`Step` in `spec.py`); unknown `op` values fail with `unsupported_operation`. Literal values are
scalars only (≤ 1,000 chars; lists ≤ 1,000 items). M3 extras enforced by the models:
`handle_missing.value` only (and always) with `fill_constant`; `validate_range` needs `min` or
`max` and `min ≤ max`; `filter_rows` value shape must match the operator; rename targets and
selected columns are unique.

Explicitly **not supported**: custom Python/lambda, shell commands, raw SQL fragments,
regular expressions with unbounded backtracking (a safe regex op may be added with limits),
file system paths, network calls, imports, `eval`/`exec`.

Adding an operation requires: Pydantic param model, schema-flow rule (how it changes
columns/types), compiler templates per engine (pandas, sql, pyspark runtimes and the capability
matrix in `app/compiler/analysis.py`), negative tests, execution tests, and a doc update here and
in [compiler.md](compiler.md).

**Compilation (M4).** Every operation above compiles to pandas, PostgreSQL SQL, PySpark
(compile-only) and YAML; target-specific restrictions (e.g. `fill_mean`/`fill_median` only on
`float`, no `float→decimal` or `float/decimal/timestamp→string` casts, no PySpark postgres
destination) are rejected with `422 compile_unsupported`, never approximated. Normative
runtime semantics (null tokens, strict parsing, null comparison, dedupe order, failure
policies, quality gate): [compiler.md §4](compiler.md).

## 5. Validation rules

1. Spec parses as `PipelineSpec` (`extra="forbid"` everywhere — unknown fields rejected).
2. `spec_version` supported; `op` values in the allowlist; params match op schema.
3. Step ids unique; at least one transformation or validation step.
4. Column-flow simulation: every referenced column exists at that point; casts are legal;
   numeric-only strategies only on numeric columns; output columns are non-empty.
5. Source dataset exists and the caller can access it; declared schema matches the profile.
6. Output connection is allowlisted; table/schema names valid; `mode` allowed by policy.
7. Execution limits within platform maxima.
8. Size limits: ≤ 100 steps, ≤ 500 columns, spec document ≤ 256 KB.

Each finding: `{severity: error|warning, code, path: "steps[2].params.columns[0]", message}`.
Any `error` blocks approval.

Implemented in M3 (`validation.py`) — codes: `unknown_column` (with the step that dropped or
renamed it), `column_collision`, `strategy_type_mismatch`, `value_type_mismatch`, `illegal_cast`,
`type_mismatch`, `operator_type_mismatch`, `empty_output`, `dataset_mismatch`, `schema_mismatch`,
`destination_not_registered`, `invalid_policy_step`, `spec_too_large`, warning
`no_quality_steps`; planner-level: `invalid_json`, `schema_violation`, `unsupported_operation`,
`invalid_citation`, `no_steps`, `missing_name`; revision warning `dataset_schema_changed`.
Legal casts: anything ↔ `string`, numeric ↔ numeric, `boolean` ↔ `integer`, `date` ↔ `timestamp`.
Rules 6 (mode policy) and 7 (platform maxima beyond the model bounds) and execution-time checks
are M5.

## 6. Error handling at runtime

| Policy | Meaning |
|--------|---------|
| `reject_row` | Row is moved to the rejected set with `step_id` and reason; processing continues |
| `set_null` | Value replaced by null (cast failures only) |
| `fail_pipeline` | Stop; no partial write (destination writes are transactional) |

Run outcome records: rows read / written / rejected per step, duration per step, exit
status, truncated logs, and the spec version hash. A run fails if the pipeline failure policy
fails it (§3.6), any `fail_pipeline` triggers, limits are exceeded, or the sandbox exits non-zero.

## 7. Versioning

- `spec_version` versions the **format**; breaking format changes bump the major version and
  ship a migration for stored specs.
- Each pipeline has monotonically increasing **content versions** (1, 2, 3…), each stored
  immutably with a SHA-256 hash of its canonical JSON.
- Approval records `(pipeline_id, version, hash, approver, timestamp)`; any edit creates a
  new version that requires fresh approval.
- Executions reference the exact version and hash; generated code is reproducible from them.
