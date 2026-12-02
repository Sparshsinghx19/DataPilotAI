"""Generated PostgreSQL scripts executed against a live server, compared with the documented
expectations and with the pandas target (cross-target equivalence). Opt in::

    DATAPILOT_INTEGRATION=1 uv run pytest tests/compiler/test_sql_integration.py
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
import pytest

from app.compiler.analysis import analyze
from app.compiler.core import compile_spec
from app.core.config import get_settings
from tests.compiler import cases
from tests.compiler.fixtures import provenance
from tests.compiler.harness import run_pandas
from tests.compiler.sql_runner import _dsn, run_sql

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("DATAPILOT_INTEGRATION") != "1",
        reason="set DATAPILOT_INTEGRATION=1 with PostgreSQL running",
    ),
]


def _sql(spec: Any, csv_text: str, setup: str = "", review: bool = False) -> dict[str, Any]:
    out = compile_spec(spec, "sql", provenance(requires_review=review))
    return asyncio.run(
        run_sql(
            get_settings(),
            out.files["pipeline.sql"],
            out.files["load_input.sql"],
            csv_text,
            setup=setup,
        )
    )


def _norm_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (float(v) if isinstance(v, int | float) and not isinstance(v, bool) else v)
        for k, v in record.items()
    }


@pytest.mark.parametrize("case", cases.CASES, ids=[c.name for c in cases.CASES])
def test_sql_matches_expectations_and_pandas(case: cases.Case, tmp_path: Path) -> None:
    result = _sql(case.spec, case.csv)
    if case.failure_step:
        assert result["failure"] is not None
        marker = (
            "quality failed"
            if case.failure_step == "quality"
            else f"step {case.failure_step} failed"
        )
        assert marker in result["failure"], result["failure"]
        assert result["output"] == []
        return
    assert result["failure"] is None, result["failure"]
    types = {n: s.type for n, s in analyze(case.spec, "sql").output_columns.items()}
    cases.assert_rows(cases.normalise(result["output"], types), case.output, ordered=False)
    got = {r["input_row"]: (r["step_id"], r["reason"]) for r in result["rejected"]}
    assert got == case.rejected
    # Cross-target: the rejected records are the same values in both engines.
    pandas = run_pandas(case.spec, case.csv, tmp_path)
    pandas_records = {int(r["input_row"]): _norm_record(r["record"]) for r in pandas["rejected"]}
    sql_records = {r["input_row"]: _norm_record(r["record"]) for r in result["rejected"]}
    assert sql_records == pandas_records


@pytest.mark.parametrize("mode", ["append", "replace", "fail_if_exists"])
def test_postgres_destination_modes(mode: str) -> None:
    schema = f"dp_dest_{uuid.uuid4().hex[:10]}"
    spec = cases.spec(
        [("k", "string", True), ("v", "integer", True)],
        [{"id": "nn", "op": "validate_not_null", "params": {"columns": ["k"]}}],
        output={
            "type": "postgres",
            "connection_id": "warehouse",
            "schema": schema,
            "table": "facts",
            "mode": mode,
        },
    )
    exists = mode != "fail_if_exists"
    setup = f'CREATE SCHEMA "{schema}";'
    if exists:
        table = f'"{schema}"."facts"'  # test-generated identifier, pattern-checked by the spec
        setup += f"CREATE TABLE {table} (k text, v bigint); "
        setup += f"INSERT INTO {table} VALUES ('old', 0);"  # noqa: S608

    async def rows() -> list[tuple[Any, ...]]:
        conn = await asyncpg.connect(_dsn(get_settings()))
        try:
            return [
                tuple(r)
                for r in await conn.fetch(f'SELECT k, v FROM "{schema}"."facts" ORDER BY v')  # noqa: S608
            ]
        finally:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await conn.close()

    result = _sql(spec, "k,v\na,1\n,2\nb,3\n", setup=setup)
    assert result["failure"] is None, result["failure"]
    data = asyncio.run(rows())
    expected = [("a", 1), ("b", 3)]
    if mode == "append":
        expected = [("old", 0), *expected]
    assert data == expected


def test_fail_if_exists_refuses_an_existing_table() -> None:
    schema = f"dp_dest_{uuid.uuid4().hex[:10]}"
    spec = cases.spec(
        [("k", "string", True)],
        [{"id": "t", "op": "trim_whitespace", "params": {"columns": ["k"]}}],
        output={
            "type": "postgres",
            "connection_id": "warehouse",
            "schema": schema,
            "table": "facts",
            "mode": "fail_if_exists",
        },
    )
    try:
        result = _sql(
            spec,
            "k\na\n",
            setup=f'CREATE SCHEMA "{schema}"; CREATE TABLE "{schema}"."facts" (k text);',
        )
        assert result["failure"] is not None
        assert "already exists" in result["failure"]
    finally:

        async def drop() -> None:
            conn = await asyncpg.connect(_dsn(get_settings()))
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await conn.close()

        asyncio.run(drop())


def test_hostile_literals_do_not_execute() -> None:
    """Values crafted to break out of SQL quoting stay data, and dp_input is untouched."""
    case = next(c for c in cases.CASES if c.name == "hostile_names_and_literals")
    result = _sql(case.spec, case.csv)
    assert result["failure"] is None
    assert len(result["output"]) == 6  # dp_input was not dropped; every value round-tripped


def test_review_required_script_aborts_before_writing() -> None:
    case = next(c for c in cases.CASES if c.name == "all_ops")
    result = _sql(case.spec, case.csv, review=True)
    assert result["failure"] is not None
    assert "requires human review" in result["failure"]
    assert result["output"] == []
    assert result["rejected"] == []


_PG_CONTAINER = os.getenv("DATAPILOT_PG_CONTAINER", "datapilot-postgres-1")
_REMOTE_DIR = "/tmp"  # noqa: S108 - inside the throwaway test container, unique file names


def _docker(args: list[str], stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    docker = shutil.which("docker") or "docker"
    return subprocess.run(  # noqa: S603 - fixed argv, test-generated values only
        [docker, *args], input=stdin, capture_output=True, timeout=60, check=False
    )


def _psql(args: list[str], stdin: bytes = b"", env: str = "") -> subprocess.CompletedProcess[bytes]:
    """Runs the real psql client inside the Compose PostgreSQL container."""
    settings = get_settings()
    command = ["exec", "-i", *(["-e", env] if env else []), _PG_CONTAINER, "psql", "-X", "-q"]
    command += ["-U", settings.postgres_user, "-d", settings.postgres_db, *args]
    return _docker(command, stdin)


@pytest.mark.parametrize(
    "name", ["all_ops", "hostile_names_and_literals", "fail_pipeline_validation"]
)
def test_scripts_run_unmodified_under_real_psql(name: str) -> None:
    """The package as shipped (psql meta-commands included): load_input.sql reads the CSV from
    stdin, pipeline.sql runs in one transaction. Guards against psql-only syntax errors that the
    driver-based tests cannot see."""
    if shutil.which("docker") is None or _psql(["-c", "SELECT 1"]).returncode != 0:
        pytest.skip("real psql needs the Compose PostgreSQL container")
    case = next(c for c in cases.CASES if c.name == name)
    out = compile_spec(case.spec, "sql", provenance())
    schema = f"dp_psql_{uuid.uuid4().hex[:12]}"  # test-generated identifier
    env = f"PGOPTIONS=-c search_path={schema}"
    remote = f"{_REMOTE_DIR}/{schema}"
    assert _psql(["-c", f'CREATE SCHEMA "{schema}"']).returncode == 0
    try:
        for script in ("load_input.sql", "pipeline.sql"):
            copied = _docker(
                ["exec", "-i", _PG_CONTAINER, "sh", "-c", f"cat > {remote}-{script}"],
                out.files[script].encode(),
            )
            assert copied.returncode == 0, copied.stderr
        loaded = _psql(["-f", f"{remote}-load_input.sql"], case.csv.encode(case.encoding), env)
        assert loaded.returncode == 0, loaded.stderr.decode()
        ran = _psql(["-f", f"{remote}-pipeline.sql"], env=env)
        counts = "SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()"
        if case.failure_step:
            assert ran.returncode != 0
            assert f"step {case.failure_step} failed" in ran.stderr.decode()
            tables = _psql(["-tA", "-c", counts], env=env)
            assert tables.stdout.decode().strip() == "1"  # only dp_input: nothing was written
            return
        assert ran.returncode == 0, ran.stderr.decode()
        query = "SELECT (SELECT count(*) FROM dp_output), (SELECT count(*) FROM dp_rejected)"
        count = _psql(["-tA", "-c", query], env=env)
        assert count.stdout.decode().strip() == f"{len(case.output)}|{len(case.rejected)}"
    finally:
        _psql(["-c", f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'])
        _docker(["exec", _PG_CONTAINER, "sh", "-c", f"rm -f {remote}-*"])


@pytest.mark.parametrize(
    "name", ["warn_above_limit", "fail_above_limit", "strict_one_violation", "empty_input_strict"]
)
def test_failure_policy_scripts_under_real_psql(name: str) -> None:
    """Spec 1.1 failure policies through the shipped scripts and the real psql client: the
    summary NOTICE (status + warnings) on success, a rolled-back run on failure."""
    from tests.compiler.test_failure_policies import POLICY_CASES

    if shutil.which("docker") is None or _psql(["-c", "SELECT 1"]).returncode != 0:
        pytest.skip("real psql needs the Compose PostgreSQL container")
    case = next(c for c in POLICY_CASES if c.name == name)
    out = compile_spec(case.spec, "sql", provenance())
    schema = f"dp_psql_{uuid.uuid4().hex[:12]}"  # test-generated identifier
    env = f"PGOPTIONS=-c search_path={schema}"
    remote = f"{_REMOTE_DIR}/{schema}"
    assert _psql(["-c", f'CREATE SCHEMA "{schema}"']).returncode == 0
    try:
        for script in ("load_input.sql", "pipeline.sql"):
            copied = _docker(
                ["exec", "-i", _PG_CONTAINER, "sh", "-c", f"cat > {remote}-{script}"],
                out.files[script].encode(),
            )
            assert copied.returncode == 0, copied.stderr
        loaded = _psql(["-f", f"{remote}-load_input.sql"], case.csv.encode(), env)
        assert loaded.returncode == 0, loaded.stderr.decode()
        ran = _psql(["-f", f"{remote}-pipeline.sql"], env=env)
        stderr = ran.stderr.decode()
        counts = "SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()"
        if case.failure:
            assert ran.returncode != 0
            assert "quality failed" in stderr, stderr
            tables = _psql(["-tA", "-c", counts], env=env)
            assert tables.stdout.decode().strip() == "1"  # only dp_input: nothing published
            return
        assert ran.returncode == 0, stderr
        line = next(x for x in stderr.splitlines() if "datapilot_summary" in x)
        summary = json.loads(line.split("datapilot_summary ", 1)[1])
        assert summary["status"] == case.status
        assert [w["code"] for w in summary["warnings"]] == case.warnings
    finally:
        _psql(["-c", f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'])
        _docker(["exec", _PG_CONTAINER, "sh", "-c", f"rm -f {remote}-*"])
