# DataPilot AI — Pipeline Specification (v1)

Status: **design only**. Pydantic models, validators, and the compiler are implemented in
Milestones 3–5. This document is the contract those implementations must follow.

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
quality:
  max_rejected_ratio: 0.05              # fail if more than 5% of rows are rejected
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

Future: `parquet`, `postgres_table` (approved connection, read-only).

### 3.3 `schema` (expected input)
`columns[]`: `name` (`^[A-Za-z_][A-Za-z0-9_ ]{0,127}$`), `type`, `nullable`.
Supported types: `string`, `integer`, `decimal`, `float`, `boolean`, `date`, `timestamp`.
The schema must match the dataset's profiled schema (validator checks drift).

### 3.4 `steps` (transformations)
Ordered list. Each step: `id` (unique, `^[a-z][a-z0-9_]{0,63}$`), `op` (allowlisted),
`params` (validated against that op's schema), optional `description`.

### 3.5 `output` (destination)
| `type` | Fields | Notes |
|--------|--------|-------|
| `postgres` | `connection_id`, `schema`, `table`, `mode` | Connection must be in the admin-managed allowlist; credentials resolved by the worker, never in the spec |

Future: `csv_file` / `parquet_file` to managed storage.

### 3.6 `quality`
`max_rejected_ratio` (0–1), `rejected_rows_output` (bool). Exceeding the ratio fails the run.

### 3.7 `execution`
`engine` (`pandas`), `timeout_seconds` (1–3600), `memory_mb` (128–8192), `cpu` (0.25–4).
Platform-enforced maxima override spec values.

## 4. Supported operations (allowlist v1)

| `op` | Params | Behaviour |
|------|--------|-----------|
| `read_csv` | implicit from `source` | Load input; enforce declared schema |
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
| `write_postgres` | implicit from `output` | Write via approved connection, batched, transactional |

Explicitly **not supported**: custom Python/lambda, shell commands, raw SQL fragments,
regular expressions with unbounded backtracking (a safe regex op may be added with limits),
file system paths, network calls, imports, `eval`/`exec`.

Adding an operation requires: Pydantic param model, schema-flow rule (how it changes
columns/types), compiler templates per engine, negative tests, and a doc update here.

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

## 6. Error handling at runtime

| Policy | Meaning |
|--------|---------|
| `reject_row` | Row is moved to the rejected set with `step_id` and reason; processing continues |
| `set_null` | Value replaced by null (cast failures only) |
| `fail_pipeline` | Stop; no partial write (destination writes are transactional) |

Run outcome records: rows read / written / rejected per step, duration per step, exit
status, truncated logs, and the spec version hash. A run fails if `max_rejected_ratio` is
exceeded, any `fail_pipeline` triggers, limits are exceeded, or the sandbox exits non-zero.

## 7. Versioning

- `spec_version` versions the **format**; breaking format changes bump the major version and
  ship a migration for stored specs.
- Each pipeline has monotonically increasing **content versions** (1, 2, 3…), each stored
  immutably with a SHA-256 hash of its canonical JSON.
- Approval records `(pipeline_id, version, hash, approver, timestamp)`; any edit creates a
  new version that requires fresh approval.
- Executions reference the exact version and hash; generated code is reproducible from them.
