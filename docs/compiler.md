# DataPilot AI — Deterministic Pipeline Compiler (Milestone 4)

The compiler turns one **authorised, immutable, valid** `PipelineSpec` version into portable code
plus a reproducible package. It is pure: no database, network, object storage, clock, LLM or
raw records. The same spec, target and compiler version always produce byte-identical files and
the same package sha256.

Code: `apps/api/app/compiler/` (`analysis.py` capability matrix and schema flow, `core.py`
entry point and packaging, `render.py` quoting primitives and provenance headers, `targets/`
one generator per target, `runtime/` the bundled runtime libraries). Lifecycle and APIs:
`app/services/artifacts.py`, `app/api/v1/routes/pipelines.py`, `app/models/artifact.py`
(migration `0010`). UI: `apps/web/src/components/pipelines/code-workspace.tsx`.

## 1. Hand-off and pre-checks

1. The spec is loaded **only** through `services.pipelines.spec_for_compilation` (D49):
   workspace-scoped (other workspaces get 404), `status == "valid"` only (`409
   version_not_valid`), re-parsed and re-hashed against the stored `spec_hash` (`409
   spec_integrity_error`). No dataset or record is read.
2. `analysis.analyze` checks `spec_version` is supported (`1.0`), **re-runs the deterministic M3
   validator** on a snapshot rebuilt from the spec (an invalid spec is never compiled, whoever
   produced it: LLM, clarification answers or the M3.1 `select_columns` reordering), then
   simulates the evolving schema step by step with the same code as the planner
   (`validation._Flow`), so compiler and planner agree on which columns exist, with which type,
   before and after every step.
3. Target capability rules (§3) reject what a target cannot represent exactly. Errors are
   returned as `422 compile_unsupported` with one `details[]` entry per issue (`type` = issue
   code, `field` = spec path) and an actionable message. Nothing is approximated.

Review status: `requires_review` (a revision removed or weakened a policy-backed constraint) is
carried into the result, the manifest (`review.requires_review`, `runnable_release: "blocked"`,
`approved: false` always — approval is an M6 execution-time record), the provenance header of
every file, and the generated code itself: pandas and PySpark code raise at start-up, the SQL
script raises inside its transaction before touching any table. There is no override. The API
serves the files for inspection but refuses the package download (`409 review_required`).

## 2. Targets

| Target | Files | Runtime | Verification |
|---|---|---|---|
| `pandas` | `pipeline.py`, `datapilot_runtime.py`, `requirements.txt` | Python ≥ 3.11, pandas ≥ 2.2 (+ sqlalchemy, psycopg for postgres outputs) | **Execution-tested**: every semantic case runs in tests; CLI, env bindings and exit codes tested |
| `sql` | `pipeline.sql`, `load_input.sql` | PostgreSQL ≥ 15, psql | **Execution-tested** against PostgreSQL 17 (opt-in integration tests): results compared with expected rows **and** with pandas output; the shipped scripts also run unmodified through the real `psql` client |
| `pyspark` | `pipeline_spark.py`, `datapilot_spark_runtime.py`, `requirements.txt` | Python ≥ 3.11, PySpark ≥ 3.5 | **Compile-only**: no Java/Spark in the verification environment. Parsed (AST), structure and literal-only calls checked; never executed by DataPilot |
| `yaml` | `pipeline.yaml` | Declarative (M6 worker or a compatible orchestrator) | **Round-trip tested**: YAML loads back to the identical `PipelineSpec` |

**Managed execution (M6):** only `pandas` packages run inside DataPilot, in the Docker runner
(see [execution.md §7](execution.md) for the full capability matrix). SQL, PySpark and YAML
packages are for external execution. The worker re-verifies the package sha256 and zip
structure, and recompiles the spec to confirm the code is byte-identical, before any run. No
compiler output changed in M6 (`COMPILER_VERSION` stays 1.2.1).

Every package (zip, fixed timestamps and permissions, sorted entries) also holds `spec.json`
(canonical JSON; its sha256 is the version's `spec_hash`), `manifest.json` (format
`datapilot.artifact.v1`, compiler version, target, runtime, verification level, pipeline id,
version, spec hash, source kind, review block, bindings, dependencies, per-file sha256 and size,
warnings) and `README.md` (run instructions, bindings, warnings and limitations).

## 3. Target × operation matrix

All 11 allowlisted operations are supported on every executable target, with the restrictions
below (applied identically to pandas, sql and pyspark; `yaml` exports any valid spec).

| Operation | pandas | sql | pyspark | Restriction (rejected, never approximated) |
|---|---|---|---|---|
| `select_columns` | ✓ | ✓ | ✓ compile-only | — |
| `rename_columns` | ✓ | ✓ | ✓ compile-only | — |
| `remove_duplicates` | ✓ | ✓ | ✓ compile-only | — (input order defines first/last) |
| `handle_missing` | ✓ | ✓ | ✓ compile-only | `fill_mean`/`fill_median` only on `float` columns (integer/decimal would need undefined rounding); `fill_constant` literal must parse as the column type |
| `cast_types` | ✓ | ✓ | ✓ compile-only | `float`/`decimal`/`timestamp` → `string` (engine-specific formatting) and `float` → `decimal` (engine-specific precision) are rejected |
| `trim_whitespace` | ✓ | ✓ | ✓ compile-only | — |
| `filter_rows` | ✓ | ✓ | ✓ compile-only | literals must be valid for the column type (ISO dates/timestamps, finite numbers, no NUL) |
| `validate_not_null` | ✓ | ✓ | ✓ compile-only | — |
| `validate_range` | ✓ | ✓ | ✓ compile-only | finite bounds |
| `validate_unique` | ✓ | ✓ | ✓ compile-only | — |
| `validate_allowed_values` | ✓ | ✓ | ✓ compile-only | literals valid for the column type |

| Destination | pandas | sql | pyspark | yaml |
|---|---|---|---|---|
| `managed_dataset` (CSV output binding / `dp_output`) | ✓ | ✓ | ✓ (directory of CSV part files) | ✓ |
| `postgres` (`append`, `replace`, `fail_if_exists`) | ✓ (transactional; URL from env) | ✓ (same transaction) | ✗ `unsupported_destination`: transactional replace/append cannot be guaranteed | ✓ |

The live matrix is served by `GET /api/v1/pipelines/compiler`; per-version support (with the
exact issues) by `GET /api/v1/pipelines/{id}/versions/{n}/artifacts`.

## 4. Normative semantics (identical in every executable target)

- **Input.** CSV with the declared columns in order (header must match when `header: true`;
  wrong field counts fail the run). Null tokens: pandas' default NA set (`""`, `NA`, `NULL`,
  `null`, `NaN`, `None`, `N/A`, `#N/A`, …), the set M1 profiling used. Values are parsed
  strictly per declared type after trimming ASCII whitespace (space, tab, CR, LF); a row with an
  unparseable value is rejected at step `input`. Integers are 64-bit, floats finite doubles,
  decimals exact, booleans `true/True/TRUE/false/False/FALSE`, dates `YYYY-MM-DD`, timestamps
  `YYYY-MM-DD[ T]HH:MM:SS[.ffffff]` (naive).
- **Ordering.** Steps run exactly in spec order; nothing is reordered by the compiler. Input
  row order (1-based `input_row`) is preserved and defines `keep: first|last`.
- **Nulls.** Comparisons with null are false: a null never passes a filter condition other than
  `is_null`, is never out of range, never violates allowed values, and a key containing a null
  is never a duplicate in `validate_unique`. `remove_duplicates` treats nulls as equal (like
  pandas `drop_duplicates`).
- **Deduplication.** `remove_duplicates` keeps the first/last row per key (all columns when
  `subset` is null). `validate_unique` flags **every** row of a duplicated non-null key.
- **Fills.** `fill_mean` = exact `fsum / n`; `fill_median` = middle value or mean of the two
  middle values; `fill_mode` = most frequent value, ties broken by the smallest value; computed
  over non-null values at that step; all-null columns stay null.
- **Validation failures.** `reject_row` moves the row to the rejected output with
  `input_row` (1-based source position), `step_id`, `affected_column` (first offending column:
  first invalid input/cast column, first null column, the checked column, or the unique key
  list), `reason`, `record` (as it was at that step) and `original_record` (raw input text,
  empty fields as null; pandas re-reads only the rejected rows from the input file, SQL joins
  `dp_input`, PySpark joins the raw frame). `fail_pipeline` stops the run.
  `cast_types.on_error`: `reject_row`, `fail_pipeline` or `set_null`. A record is rejected at
  most once (first rejecting step).
- **Empty inputs (1.2.1).** Rows are selected by position, so zero-row and all-rejected inputs
  keep every column (1.2.0 crashed on them when a filter, deduplication or drop step followed;
  found by M5 synthetic testing).
- **Failure policy (spec 1.1, compiler ≥ 1.2.0).** After all steps and before any write,
  `apply_failure_policy` (pandas/pyspark) or the `dp_summary` DO block (SQL) evaluates
  `quality.failure_policy` with integer basis points: limit `floor(rows_read × bp / 10000)`,
  exceeded when `rows_rejected × 10000 > rows_read × bp` (pipeline-specification §3.6).
  `reject_and_fail_above_threshold` and `strict` fail with step `quality` (stderr JSON / SQL
  `DETAIL` carry counts by step and reason, never values); `reject_and_warn` adds a
  `rejection_threshold_exceeded` warning; `empty_input`, `all_rows_rejected` and `empty_output`
  are always warnings. Spec 1.0 documents compile to the unchanged legacy check
  `rows_read > 0 and rows_rejected / rows_read > max_ratio` (mode `legacy_max_ratio`).
  The capability matrix lists `failure_policies` per target (all four targets implement every
  mode); a missing combination would be refused with `compile_unsupported`, never approximated.
- **Run summary.** pandas/pyspark print `{status, failure_policy, rows_read, rows_written,
  rows_rejected, rows_filtered, rows_deduplicated, rejections, warnings}` (`status`:
  `succeeded` | `succeeded_with_warnings`); SQL emits the same object as
  `NOTICE: datapilot_summary {json}` and selects it before `COMMIT`. Filtering and deduplication
  counts are never rejections.
- **No partial output.** Outputs are written only after every step and the failure policy
  passed. pandas/pyspark exit with code 2 and a JSON reason on stderr; SQL raises and rolls back.
  Rejected records are written only when `quality.rejected_rows_output`.
- **SQL input binding.** `psql "$DATABASE_URL" -f load_input.sql < input.csv` (the CSV is read
  from stdin via `\copy ... FROM pstdin`; psql does not expand variables in `\copy`, so no path
  is embedded), then `psql "$DATABASE_URL" -f pipeline.sql`.
- **Postgres outputs.** `append` and `replace` require an existing table; `fail_if_exists`
  creates it and refuses an existing one. Writes are transactional.

## 5. Security of generated code

- Generated code contains **only literals and calls** into the bundled runtime (pandas, pyspark)
  or fixed SQL templates. Python literals are rendered with `repr` of plain scalars/containers
  (`render.py::py`, anything else refused); tests parse the generated module and assert every
  statement is a literal assignment or a runtime call.
- SQL identifiers are double-quoted with quote doubling (`qi`), string literals single-quoted
  with quote doubling under `standard_conforming_strings = on` (`ql`); NUL is refused.
  Identifiers are also restricted by the spec patterns (defence in depth). Hostile column names
  and values (`"; DROP TABLE`, `'); --`, backslashes, unicode) are tested end to end on
  PostgreSQL and stay data.
- Free-text fields (`description`, `source_requirement`, assumptions, policy excerpts) never
  reach executable code; provenance headers contain only server-controlled values (UUID,
  integer version, hex hash, compiler version).
- No paths: input and output are runtime bindings (`--input/--output/--rejected` or
  `DATAPILOT_INPUT/OUTPUT/REJECTED`); postgres credentials come from
  `DATAPILOT_CONNECTION_<ID>` (a SQLAlchemy URL) at run time. Packages never contain
  credentials, storage keys, internal paths or DataPilot URLs, and need no DataPilot
  connectivity.

## 6. Privacy and portability

- Uploaded-dataset and schema-only specs compile the same way: the compiler only needs the
  declared schema. The dataset id appears in the manifest as provenance only.
- Schema-only plans are **not** bound to data by compilation. The package states
  `binding_required: true` and a warning that DataPilot itself cannot run it; the user binds
  matching data on their own infrastructure. `spec.bound_dataset_id()` still refuses
  schema-only plans, so M6 cannot execute them inside DataPilot until binding exists.
- Generated code depends only on the declared runtime (no cloud SDKs), so packages run on
  private infrastructure (D42).

## 7. Artifact lifecycle and APIs

See `docs/api-specification.md` §5b. One stored artifact per (version, target, compiler
version); compiling again returns it (`200`) instead of storing a duplicate (a unique
constraint resolves concurrent requests). Packages are stored through `ObjectStorage` under
`ws/<workspace>/artifacts/<pipeline>/<artifact>.zip`, re-verified against their sha256 on every
read (`409 artifact_integrity_error`). Bounded by `ARTIFACT_MAX_PER_WORKSPACE` (default 200,
`409 artifact_quota_exceeded`) and `ARTIFACT_MAX_PACKAGE_BYTES` (default 2 MiB, `413`).
Deleting an artifact removes the row and the stored package and frees quota; recompiling
reproduces the same package bytes. Compilation is rate limited (upload bucket) and requires a
writable role; viewers can read and download.

## 8. Versioning

`COMPILER_VERSION` (currently **1.1.0**) is part of the artifact key. Any change to generated
bytes must bump it, so a stored package is never confused with a different compilation. 1.1.0
added the SQL review guard, removed an environment override of the review guard from the
pandas/PySpark runtimes, and fixed `load_input.sql` for real psql (1.0.0 used `:'input_file'`
inside `\copy`, which psql does not expand).

## 9. Limitations

- PySpark is compile-only until a Spark runtime is available for verification.
- SQL targets PostgreSQL only; `dp_output` has no row order (export with `ORDER BY`), rejected
  records are `jsonb`.
- Text formatting of floating-point values differs between engines; values are equal.
- Compilation proves representability, not policy compliance (M5). Destination registration is
  re-checked by M5/M6.
- YAML needs a DataPilot-compatible runner.
- Artifacts of an older compiler version stay listed (and count toward quota) until deleted.
