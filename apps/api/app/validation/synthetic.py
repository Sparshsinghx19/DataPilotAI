"""Bounded synthetic testing of compiled pipelines (M5).

1. ``generate`` builds small synthetic CSV fixtures from the declared schema and the steps
   (valid rows, nulls, boundary and out-of-range values, disallowed values, malformed dates and
   numbers, duplicates, padded and hostile strings, multi-violation rows, empty input, all-invalid
   input and rejection-threshold boundaries). No customer data is ever used.
2. ``oracle.run`` computes the expected result independently of the compiled runtimes.
3. The deterministic compiler (never an LLM) produces the pandas package, which runs inside
   the M6 execution sandbox (``app.execution.sandbox``: the hardened runner container when
   ``EXECUTION_SANDBOX=docker``), with bounded fixtures, a wall-clock timeout and no
   destination (managed-dataset outputs only: plans with a Postgres destination are not
   executed). Without a usable sandbox the pandas evidence is reported as unavailable.
   PostgreSQL runs only when an isolated verification database is configured
   (``VALIDATION_SQL_URL``), inside a throwaway schema with a statement timeout. This is
   synthetic verification, not execution (M6).
"""

from __future__ import annotations

import ast
import csv
import datetime as dt
import io
import json
import math
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import yaml  # type: ignore[import-untyped]

from app.compiler.core import CompileError, compile_spec
from app.compiler.render import Provenance
from app.execution.sandbox import (
    CODE_FILES,
    Limits,
    ProcessSandbox,
    Sandbox,
    SandboxUnavailable,
)
from app.pipelines import quality as quality_policy
from app.pipelines.spec import (
    CastTypesStep,
    FilterRowsStep,
    PipelineSpec,
    PostgresOutput,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
)
from app.validation import oracle
from app.validation.models import Issue

MAX_ROWS = 200
RUN_TIMEOUT_SECONDS = 30
HOSTILE = 'x,"y"\';DROP é漢'
_RESERVED_TOKENS = {"NULL", "null", "NA", "N/A", "NaN", "nan", "None", "n/a", "#N/A", "<NA>"}


@dataclass
class Fixture:
    name: str
    purpose: str
    header: list[str]
    rows: list[list[str]]

    def csv(self) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(self.header)
        writer.writerows(self.rows)
        return buffer.getvalue()


@dataclass
class TargetRun:
    target: str
    status: str  # passed | failed | unavailable | compile_only | skipped
    detail: str = ""
    fixtures: list[dict[str, Any]] = field(default_factory=list)
    duration_ms: float | None = None


# ------------------------------------------------------------------------------- generator


def _final_type(spec: PipelineSpec, column: str) -> str:
    """The type a column's text is eventually parsed as (its first cast from string)."""
    declared = {c.name: c.type for c in spec.schema_.columns}[column]
    for step in spec.steps:
        if isinstance(step, CastTypesStep) and column in step.params.casts and declared == "string":
            return step.params.casts[column]
    return declared


def _text(value: Any, type_: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float) and type_ == "integer":
        return str(int(value))
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _shift(value: Any, type_: str, delta: int) -> Any:
    if type_ == "date":
        return dt.date.fromisoformat(str(value)) + dt.timedelta(days=delta)
    if type_ == "timestamp":
        return dt.datetime.fromisoformat(str(value).replace("T", " ")) + dt.timedelta(seconds=delta)
    if type_ in {"integer", "decimal", "float"}:
        return Decimal(str(value)) + delta
    return f"{value}{'~' if delta > 0 else '!'}"


_DEFAULT = {
    "string": "alpha",
    "integer": 7,
    "decimal": Decimal("12.50"),
    "float": 3.25,
    "boolean": True,
    "date": dt.date(2024, 3, 15),
    "timestamp": dt.datetime(2024, 3, 15, 10, 30, 0),
}
_INVALID = {
    "integer": "12x",
    "decimal": "1.2.3",
    "float": "abc",
    "boolean": "maybe",
    "date": "2024-02-30",
    "timestamp": "2024-13-01 25:00:00",
}


def _passing(spec: PipelineSpec, column: str, type_: str) -> Any:
    """A value for ``column`` that passes every and-combined filter and validation on it."""
    value: Any = _DEFAULT[type_]
    for step in spec.steps:
        p: Any = step.params
        if isinstance(step, FilterRowsStep):
            for c in p.conditions:
                if c.column != column or c.value is None:
                    continue
                if c.operator in {"eq", "in"}:
                    value = c.value[0] if isinstance(c.value, list) else c.value
                elif c.operator in {"gte", "lte"}:
                    value = c.value
                elif c.operator == "gt":
                    value = _shift(c.value, type_, 1)
                elif c.operator == "lt":
                    value = _shift(c.value, type_, -1)
                if p.combine == "or":
                    break
        elif isinstance(step, ValidateRangeStep) and p.column == column:
            if p.min is not None:
                value = p.min if p.inclusive else _shift(p.min, type_, 1)
            elif p.max is not None:
                value = p.max if p.inclusive else _shift(p.max, type_, -1)
        elif isinstance(step, ValidateAllowedValuesStep) and p.column == column:
            value = p.values[0]
    return value


def generate(spec: PipelineSpec) -> list[Fixture]:
    header = [c.name for c in spec.schema_.columns]
    finals = {c: _final_type(spec, c) for c in header}
    declared = {c.name: c.type for c in spec.schema_.columns}
    base = {c: _text(_passing(spec, c, finals[c]), finals[c]) for c in header}
    variants: list[tuple[str, dict[str, str]]] = [("valid row", dict(base))]

    def vary(label: str, column: str, text: str) -> None:
        if text in _RESERVED_TOKENS:
            return
        row = dict(base)
        row[column] = text
        variants.append((label, row))

    for c in header:
        t = finals[c]
        vary(f"null {c}", c, "")
        if t in _INVALID:
            vary(f"malformed {t} in {c}", c, _INVALID[t])
        if t == "string":
            vary(f"padded {c}", c, f"  {base[c]}  ")
            vary(f"hostile text in {c}", c, HOSTILE)
    for step in spec.steps:
        p: Any = step.params
        if isinstance(step, ValidateRangeStep):
            rt = finals.get(p.column)
            if rt is None:
                continue
            for bound in (p.min, p.max):
                if bound is not None:
                    for delta in (-1, 0, 1):
                        vary(
                            f"{p.column} near bound {bound}",
                            p.column,
                            _text(_shift(bound, rt, delta), rt),
                        )
        elif isinstance(step, ValidateAllowedValuesStep) and p.column in finals:
            vary(f"disallowed {p.column}", p.column, "ZZZ_not_allowed")
        elif isinstance(step, FilterRowsStep):
            for c in p.conditions:
                if c.column in finals and c.value is not None and not isinstance(c.value, list):
                    t = finals[c.column]
                    for delta in (-1, 0, 1):
                        vary(
                            f"{c.column} at filter boundary {c.value}",
                            c.column,
                            _text(_shift(c.value, t, delta), t),
                        )
                elif c.column in finals and isinstance(c.value, list):
                    vary(f"{c.column} outside filter set", c.column, "ZZZ_other")
    variants.append(("duplicate of the valid row", dict(base)))
    nn = [
        c
        for s in spec.steps
        if isinstance(s, ValidateNotNullStep)
        for c in s.params.columns
        if c in finals
    ]
    if len(nn) >= 2 or (nn and any(finals[c] in _INVALID for c in header)):
        row = dict(base)
        for c in nn:
            row[c] = ""
        typed = [c for c in header if finals[c] in _INVALID and c not in nn]
        if typed:
            row[typed[0]] = _INVALID[finals[typed[0]]]
        variants.append(("multiple violations in one record", row))
    rows = [[r[c] for c in header] for _, r in variants][:MAX_ROWS]
    fixtures = [
        Fixture(
            "main", "; ".join(dict.fromkeys(label for label, _ in variants))[:600], header, rows
        ),
        Fixture("empty", "zero-row input", header, []),
    ]
    rejecting = next((c for c in header if declared[c] != "string"), None)
    if rejecting is None and nn:
        rejecting = nn[0]
    if rejecting is not None:
        bad = dict(base)
        bad[rejecting] = (
            _INVALID.get(declared[rejecting], "") if declared[rejecting] != "string" else ""
        )
        fixtures.append(
            Fixture(
                "all_invalid",
                f"every record invalid in {rejecting}",
                header,
                [[bad[c] for c in header] for _ in range(5)],
            )
        )
        bp = getattr(spec.quality, "threshold_basis_points", None)
        if bp is not None:
            total = 100
            limit = quality_policy.rejection_limit(total, bp)
            for k, label in ((limit, "at the rejection limit"), (limit + 1, "one above the limit")):
                if k > total:
                    continue
                good = [[base[c] for c in header] for _ in range(total - k)]
                fixtures.append(
                    Fixture(
                        f"threshold_{k}",
                        f"{k} of {total} rejected ({label})",
                        header,
                        good + [[bad[c] for c in header] for _ in range(k)],
                    )
                )
    return fixtures


# ------------------------------------------------------------------------------- comparison


def _same(a: Any, b: Any, type_: str) -> bool:
    if type_ == "string":
        return (a or None) == (b or None)
    if a is None or b is None:
        return a is None and b is None
    if type_ == "float":
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-12)
    return bool(a == b)


def compare(
    expected: oracle.Result,
    output: list[dict[str, Any]] | None,
    summary: dict[str, Any] | None,
    rejected: dict[int, str],
    failure: str | None,
) -> list[str]:
    """Differences between the oracle and an actual run (empty list: identical semantics)."""
    problems: list[str] = []
    if expected.failure or failure:
        if (expected.failure is None) != (failure is None):
            problems.append(
                f"expected {'failure at ' + expected.failure if expected.failure else 'success'}, "
                f"got {'failure at ' + str(failure) if failure else 'success'}"
            )
        elif expected.failure != failure and not (expected.failure != "quality" and failure):
            problems.append(f"failed at {failure}, expected {expected.failure}")
        return problems
    if rejected != expected.rejected:
        diff = sorted(set(rejected.items()) ^ set(expected.rejected.items()))[:5]
        problems.append(f"rejected rows differ (row, step): {diff}")
    rows = output or []
    if len(rows) != len(expected.rows):
        problems.append(f"{len(rows)} output rows, expected {len(expected.rows)}")
    else:
        for i, (got, want) in enumerate(zip(rows, expected.rows, strict=True)):
            for col in expected.columns:
                t = expected.types[col]
                raw = got.get(col)
                try:
                    value = (
                        None
                        if raw in (None, "") and t != "string"
                        else (raw if t == "string" else oracle.parse(str(raw), t))
                    )
                except oracle.Invalid:
                    value = raw
                if not _same(value, want[col], t):
                    problems.append(
                        f"row {i + 1} column {col}: got {raw!r}, expected {want[col]!r}"
                    )
                    break
            if len(problems) > 5:
                break
    if summary is not None:
        if summary.get("status") != expected.status:
            problems.append(f"status {summary.get('status')}, expected {expected.status}")
        codes = [w.get("code") for w in summary.get("warnings", [])]
        if codes != expected.warnings:
            problems.append(f"warnings {codes}, expected {expected.warnings}")
        for key, count in (
            ("rows_rejected", len(expected.rejected)),
            ("rows_filtered", expected.filtered),
            ("rows_deduplicated", expected.deduplicated),
            ("rows_read", expected.read),
        ):
            if summary.get(key) != count:
                problems.append(f"{key} {summary.get(key)}, expected {count}")
    return problems


# ------------------------------------------------------------------------------- runners


def _provenance(spec: PipelineSpec) -> Provenance:
    # Compiled in memory for synthetic testing only (never stored or downloadable), so the review
    # guard is not set: the point is to observe the transformation semantics.
    return Provenance("synthetic-validation", 0, spec.content_hash(), "", False, "synthetic")


def _csv_rows(data: bytes | None) -> list[dict[str, str]]:
    if not data:
        return []
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def synthetic_limits(base: Limits | None = None) -> Limits:
    """Fixtures are tiny: a short wall clock and the configured (or default) resource limits."""
    if base is None:
        return Limits(RUN_TIMEOUT_SECONDS * 2, 768, 1.0, 64, 128, 8 * 1024 * 1024, 16 * 1024 * 1024)
    return Limits(
        timeout_seconds=min(base.timeout_seconds, RUN_TIMEOUT_SECONDS * 2),
        memory_mb=base.memory_mb,
        cpus=base.cpus,
        pids=base.pids,
        tmpfs_mb=min(base.tmpfs_mb, 128),
        max_input_bytes=8 * 1024 * 1024,
        max_output_bytes=16 * 1024 * 1024,
    )


def run_pandas(
    spec: PipelineSpec,
    fixtures: list[Fixture],
    expected: dict[str, oracle.Result | None],
    sandbox: Sandbox | None = None,
    limits: Limits | None = None,
) -> TargetRun:
    """Run the compiled pandas package on every fixture inside the execution sandbox (one
    sandbox run for all fixtures). Without a usable sandbox the evidence is reported as
    unavailable: it is never replaced by a syntax check or an unisolated run."""
    started = time.perf_counter()
    if sandbox is None:
        return TargetRun(
            "pandas",
            "unavailable",
            "No execution sandbox is configured (EXECUTION_SANDBOX=disabled); pandas semantics "
            "were not executed.",
        )
    reason = sandbox.check()
    if reason:
        return TargetRun("pandas", "unavailable", f"{reason} pandas semantics were not executed.")
    try:
        files = compile_spec(spec, "pandas", _provenance(spec)).package_files
    except CompileError as exc:
        return TargetRun("pandas", "skipped", f"not compilable: {exc}")
    code = {name: files[name] for name in CODE_FILES}
    try:
        run = sandbox.run(
            code,
            {fx.name: fx.csv().encode("utf-8") for fx in fixtures},
            limits=synthetic_limits(limits),
            label=f"syn-{uuid.uuid4().hex[:16]}",
            kind="synthetic",
        )
    except SandboxUnavailable as exc:
        return TargetRun("pandas", "unavailable", f"{exc} pandas semantics were not executed.")
    isolation = (
        "Executed in the isolated runner container."
        if sandbox.isolation == "container"
        else "Executed in a local process sandbox (development only; not an isolation boundary)."
    )
    results: list[dict[str, Any]] = []
    failed = False
    if run.exit_code != 0 or run.timed_out:
        why = (
            "timed out"
            if run.timed_out
            else "out of memory"
            if run.oom_killed
            else run.runner_error or f"sandbox exit {run.exit_code}"
        )
        for fx in fixtures:
            results.append({"fixture": fx.name, "passed": False, "problems": [why]})
        return TargetRun(
            "pandas", "failed", isolation, results, round((time.perf_counter() - started) * 1000, 3)
        )
    for fx in fixtures:
        res = run.results[fx.name]
        summary, failure = None, None
        if res.timed_out:
            results.append({"fixture": fx.name, "passed": False, "problems": ["timed out"]})
            failed = True
            continue
        if res.exit_code == 0:
            summary = res.summary
        elif res.exit_code == 2:
            failure = (res.failure or {}).get("step")
        else:
            results.append(
                {
                    "fixture": fx.name,
                    "passed": False,
                    "problems": [f"exit {res.exit_code}: {res.stderr_tail[-300:]}"],
                }
            )
            failed = True
            continue
        want = expected.get(fx.name)
        rejected = {int(r["input_row"]): r["step_id"] for r in _csv_rows(res.rejected)}
        if want is None:
            results.append(
                {
                    "fixture": fx.name,
                    "passed": None,
                    "problems": [],
                    "note": "oracle cannot model this plan; ran without an expectation",
                    "summary": summary,
                    "failure": failure,
                }
            )
            continue
        problems = compare(
            want,
            _csv_rows(res.output) if failure is None else None,
            summary,
            rejected,
            failure,
        )
        failed = failed or bool(problems)
        results.append(
            {
                "fixture": fx.name,
                "purpose": fx.purpose,
                "passed": not problems,
                "problems": problems,
                "rows": len(fx.rows),
                "expected": {
                    "rows_out": len(want.rows),
                    "rejected": len(want.rejected),
                    "failure": want.failure,
                    "warnings": want.warnings,
                },
                "actual": {"summary": summary, "failure": failure},
            }
        )
    status = "failed" if failed else "passed"
    if all(r["passed"] is None for r in results):
        status = "skipped"
    return TargetRun(
        "pandas", status, isolation, results, round((time.perf_counter() - started) * 1000, 3)
    )


async def run_sql(
    spec: PipelineSpec,
    fixtures: list[Fixture],
    expected: dict[str, oracle.Result | None],
    dsn: str | None,
) -> TargetRun:
    if not dsn:
        return TargetRun(
            "sql",
            "unavailable",
            "No isolated verification database is configured "
            "(VALIDATION_SQL_URL); PostgreSQL semantics were not executed.",
        )
    import uuid

    import asyncpg  # type: ignore[import-untyped]

    started = time.perf_counter()
    try:
        files = compile_spec(spec, "sql", _provenance(spec)).files
    except CompileError as exc:
        return TargetRun("sql", "skipped", f"not compilable: {exc}")
    script = "\n".join(x for x in files["pipeline.sql"].splitlines() if not x.startswith("\\"))
    load = "\n".join(x for x in files["load_input.sql"].splitlines() if not x.startswith("\\"))
    results: list[dict[str, Any]] = []
    failed = False
    for fx in fixtures:
        schema = f"dp_val_{uuid.uuid4().hex[:12]}"
        conn = await asyncpg.connect(dsn, timeout=10)
        notices: list[str] = []
        conn.add_log_listener(_collector(notices))
        try:
            await conn.execute(
                f'CREATE SCHEMA "{schema}"; SET search_path = "{schema}"; '
                "SET statement_timeout = '20s'"
            )
            await conn.execute(load)
            records = [tuple(None if v == "" else v for v in row) for row in fx.rows]
            if records:
                await conn.copy_records_to_table(
                    "dp_input", records=records, columns=fx.header, schema_name=schema
                )
            failure = None
            try:
                await conn.execute(script)
            except asyncpg.PostgresError as exc:
                await conn.execute("ROLLBACK")
                text = str(exc)
                failure = (
                    "quality"
                    if "quality failed" in text
                    else (
                        text.split("step ", 1)[1].split(" ", 1)[0]
                        if "datapilot step" in text
                        else "error"
                    )
                )
            summary = next(
                (
                    json.loads(n.split(" ", 1)[1])
                    for n in notices
                    if n.startswith("datapilot_summary ")
                ),
                None,
            )
            tables = {
                r["table_name"]
                for r in await conn.fetch(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = $1",
                    schema,
                )
            }
            out = (
                [dict(r) for r in await conn.fetch("SELECT * FROM dp_output")]
                if "dp_output" in tables
                else []
            )
            rej = (
                {
                    r["input_row"]: r["step_id"]
                    for r in await conn.fetch("SELECT input_row, step_id FROM dp_rejected")
                }
                if "dp_rejected" in tables
                else {}
            )
        finally:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await conn.close()
        want = expected.get(fx.name)
        if want is None:
            results.append({"fixture": fx.name, "passed": None, "problems": []})
            continue
        rows = sorted((_canonical(r, want.types) for r in out), key=_sort_key)
        problems = compare(
            _unordered(want), rows if failure is None else None, summary, rej, failure
        )
        failed = failed or bool(problems)
        results.append({"fixture": fx.name, "passed": not problems, "problems": problems})
    return TargetRun(
        "sql",
        "failed" if failed else "passed",
        "",
        results,
        round((time.perf_counter() - started) * 1000, 3),
    )


def _canonical(row: dict[str, Any], types: dict[str, str]) -> dict[str, str | None]:
    """A database row as canonical text (typed through the oracle parser, then formatted)."""
    out: dict[str, str | None] = {}
    for k, v in row.items():
        t = types.get(k, "string")
        if v is None:
            out[k] = None
        elif t == "string":
            out[k] = str(v)
        else:
            try:
                out[k] = _text(oracle.parse(str(v), t), t)
            except oracle.Invalid:
                out[k] = str(v)
    return out


def _sort_key(row: dict[str, Any]) -> str:
    return json.dumps({k: (None if v is None else str(v)) for k, v in row.items()}, sort_keys=True)


def _collector(notices: list[str]) -> Any:
    def listen(_conn: Any, message: Any) -> None:
        notices.append(str(message.message))

    return listen


def _unordered(result: oracle.Result) -> oracle.Result:
    """dp_output has no row order: compare as a multiset, both sides sorted by canonical text."""
    copy = oracle.Result()
    copy.__dict__.update(result.__dict__)
    copy.rows = sorted(
        ({k: v for k, v in r.items() if k != "#"} for r in result.rows),
        key=lambda r: _sort_key(
            {k: (None if v is None else _text(v, result.types.get(k, ""))) for k, v in r.items()}
        ),
    )
    return copy


def yaml_round_trip(spec: PipelineSpec) -> TargetRun:
    try:
        text = compile_spec(spec, "yaml", _provenance(spec)).files["pipeline.yaml"]
    except CompileError as exc:
        return TargetRun("yaml", "skipped", f"not compilable: {exc}")
    doc = yaml.safe_load(text)
    dumped = spec.model_dump(mode="json", by_alias=True)
    same = [{"id": s["id"], "op": s["op"], "params": s["params"]} for s in doc["steps"]] == [
        {"id": s["id"], "op": s["op"], "params": s["params"]} for s in dumped["steps"]
    ] and doc["quality"] == dumped["quality"]
    return TargetRun(
        "yaml",
        "passed" if same else "failed",
        "steps, parameters and quality section round-trip exactly"
        if same
        else "the YAML definition differs from the specification",
    )


def pyspark_compile(spec: PipelineSpec) -> TargetRun:
    try:
        files = compile_spec(spec, "pyspark", _provenance(spec)).files
    except CompileError as exc:
        return TargetRun(
            "pyspark", "skipped", f"not compilable: {'; '.join(i.message for i in exc.issues)}"
        )
    for name, text in files.items():
        ast.parse(text, filename=name)
    return TargetRun(
        "pyspark",
        "compile_only",
        "Generated code parses; no Spark runtime is available, so its semantics were not executed.",
    )


_LOCAL = ProcessSandbox()


def run(
    spec: PipelineSpec,
    *,
    run_pandas_target: bool = True,
    sandbox: Sandbox | str | None = "local",
    limits: Limits | None = None,
) -> tuple[list[Fixture], dict[str, oracle.Result | None], list[TargetRun], list[Issue]]:
    """Generate fixtures, compute oracle expectations and run the pandas target (blocking; call
    from a worker thread). SQL is run separately (async) by the engine when configured.

    The API always passes the configured sandbox (``app.execution.sandbox.create_sandbox``);
    ``"local"`` (the default for offline tools and unit tests) is the process sandbox."""
    box: Sandbox | None = _LOCAL if sandbox == "local" else sandbox  # type: ignore[assignment]
    fixtures = generate(spec)
    expected: dict[str, oracle.Result | None] = {}
    issues: list[Issue] = []
    for fx in fixtures:
        try:
            expected[fx.name] = oracle.run(spec, fx.header, fx.rows)
        except oracle.OracleUnsupported as exc:
            expected[fx.name] = None
            issues.append(
                Issue(
                    layer="synthetic",
                    severity="info",
                    code="oracle_unsupported",
                    message=f"The reference oracle cannot model this plan ({exc}); "
                    "synthetic results are not verified against expectations.",
                )
            )
            break
    runs: list[TargetRun] = []
    if isinstance(spec.output, PostgresOutput):
        runs.append(
            TargetRun(
                "pandas",
                "skipped",
                "Plans with a Postgres destination are not "
                "executed in synthetic testing (no destination is ever contacted).",
            )
        )
    elif run_pandas_target:
        runs.append(run_pandas(spec, fixtures, expected, box, limits))
    runs.append(yaml_round_trip(spec))
    runs.append(pyspark_compile(spec))
    return fixtures, expected, runs, issues


def decimal_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dt.date | dt.datetime):
        return value.isoformat()
    return value
