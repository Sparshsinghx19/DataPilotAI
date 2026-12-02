"""Compiler unit tests: execution semantics (pandas, in-process), determinism, security,
capability matrix, PySpark structure (compile-only) and YAML round trip. No database."""

from __future__ import annotations

import ast
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from app.compiler.analysis import TARGETS, analyze
from app.compiler.core import CompileError, compile_spec
from app.compiler.render import py, qi, ql
from app.compiler.targets.sql_target import dollar_quote
from tests.compiler import cases
from tests.compiler.fixtures import all_ops_spec, provenance
from tests.compiler.harness import run_cli, run_pandas, write_package


def _types(spec: Any) -> dict[str, str]:
    return {n: s.type for n, s in analyze(spec, "pandas").output_columns.items()}


# ---------------------------------------------------------------------------- execution


@pytest.mark.parametrize("case", cases.CASES, ids=[c.name for c in cases.CASES])
def test_pandas_execution_matches_documented_semantics(case: cases.Case, tmp_path: Path) -> None:
    result = run_pandas(case.spec, case.csv, tmp_path, encoding=case.encoding)
    if case.failure_step:
        assert result["failure"] is not None
        assert result["failure"][0] == case.failure_step
        assert result["output"] == []  # no partial output
        assert not (result["dir"] / "out.csv").exists()
        return
    assert result["failure"] is None, result["failure"]
    cases.assert_rows(cases.normalise(result["output"], _types(case.spec)), case.output, True)
    got = {int(r["input_row"]): (r["step_id"], r["reason"]) for r in result["rejected"]}
    assert got == case.rejected


def test_cli_bindings_exit_codes_and_env(tmp_path: Path) -> None:
    out = compile_spec(cases.CASES[5].spec, "pandas", provenance())  # fail_pipeline case
    write_package(out, tmp_path)
    (tmp_path / "in.csv").write_text("x\n1\n\n", encoding="utf-8")
    failed = run_cli(tmp_path, "--input", "in.csv", "--output", "o.csv")
    assert failed.returncode == 2
    assert json.loads(failed.stderr)["step"] == "nn"
    assert not (tmp_path / "o.csv").exists()
    (tmp_path / "in.csv").write_text("x\n1\n2\n", encoding="utf-8")
    ok = run_cli(
        tmp_path,
        env={
            "DATAPILOT_INPUT": "in.csv",
            "DATAPILOT_OUTPUT": "o.csv",
            "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
        },
    )
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout) == {
        "status": "succeeded",
        "failure_policy": "legacy_max_ratio",
        "rows_read": 2,
        "rows_written": 2,
        "rows_rejected": 0,
        "rows_filtered": 0,
        "rows_deduplicated": 0,
        "rejections": {},
        "warnings": [],
    }


@pytest.mark.parametrize(
    ("csv_text", "reason"),
    [("y\n1\n", "header does not match"), ("x\n1,2\n", "row 1 has 2 fields")],
)
def test_malformed_input_fails_the_run(csv_text: str, reason: str, tmp_path: Path) -> None:
    spec = cases.spec(
        [("x", "integer", True)],
        [{"id": "t", "op": "validate_not_null", "params": {"columns": ["x"]}}],
    )
    result = run_pandas(spec, csv_text, tmp_path)
    assert result["failure"][0] == "input"
    assert reason in result["failure"][1]


def test_csv_options_latin1_semicolon_no_header(tmp_path: Path) -> None:
    spec = cases.spec(
        [("name", "string", True), ("n", "integer", True)],
        [{"id": "t", "op": "trim_whitespace", "params": {"columns": ["name"]}}],
        source={
            "type": "csv",
            "dataset_id": "d",
            "options": {"delimiter": ";", "header": False, "encoding": "latin-1"},
        },
    )
    result = run_pandas(spec, "\tJosé ;1\nAnn;2\n", tmp_path, encoding="latin-1")
    assert [r["name"] for r in result["output"]] == ["José", "Ann"]


def test_review_required_package_refuses_to_run(tmp_path: Path) -> None:
    result = run_pandas(all_ops_spec(), "id\n", tmp_path, requires_review=True)
    assert result["failure"][0] == "review"
    out = compile_spec(all_ops_spec(), "pandas", provenance(requires_review=True))
    assert out.status == "review_required"
    assert "REVIEW_REQUIRED = True" in out.files["pipeline.py"]
    for target, name in (("pyspark", "pipeline_spark.py"), ("sql", "pipeline.sql")):
        code = compile_spec(all_ops_spec(), target, provenance(requires_review=True)).files[name]
        assert "ALLOW_UNREVIEWED" not in code  # no environment override of the review guard
        if target == "sql":  # aborts inside the transaction, before any table is touched
            guard = code.index("RAISE EXCEPTION 'datapilot: this plan version requires human")
            assert code.index("BEGIN;") < guard < code.index("CREATE TEMP TABLE")
        else:
            assert "REVIEW_REQUIRED = True" in code
    plain = compile_spec(all_ops_spec(), "sql", provenance()).files["pipeline.sql"]
    assert "RAISE EXCEPTION 'datapilot: this plan" not in plain
    assert out.manifest["review"] == {
        "requires_review": True,
        "runnable_release": "blocked",
        "approved": False,
    }


# ---------------------------------------------------------------------------- determinism


@pytest.mark.parametrize("target", TARGETS)
def test_compilation_is_deterministic_and_reproducible(target: str) -> None:
    spec = all_ops_spec()
    prov = provenance()
    first = compile_spec(spec, target, prov)  # type: ignore[arg-type]
    second = compile_spec(spec, target, prov)  # type: ignore[arg-type]
    assert first.files == second.files
    assert first.package == second.package
    with zipfile.ZipFile(io.BytesIO(first.package)) as archive:
        infos = archive.infolist()
        assert [i.filename for i in infos] == sorted(i.filename for i in infos)
        assert {i.date_time for i in infos} == {(1980, 1, 1, 0, 0, 0)}
        root = infos[0].filename.split("/")[0]
        assert root == f"all_ops-v3-{target}"
        manifest = json.loads(archive.read(f"{root}/manifest.json"))
        spec_json = archive.read(f"{root}/spec.json").decode()
    assert spec_json == spec.canonical_json()
    assert manifest["compiler_version"] == first.manifest["compiler_version"]
    assert manifest["review"]["approved"] is False
    for entry in manifest["files"]:
        assert (
            entry["sha256"]
            == __import__("hashlib").sha256(first.files[entry["path"]].encode()).hexdigest()
        )


def test_spec_json_hash_matches_provenance() -> None:
    spec = all_ops_spec()
    prov = provenance()
    prov = type(prov)(**{**prov.__dict__, "spec_hash": spec.content_hash()})
    out = compile_spec(spec, "sql", prov)
    assert __import__("hashlib").sha256(out.package_files["spec.json"].encode()).hexdigest() == (
        spec.content_hash()
    )


# ---------------------------------------------------------------------------- security


def test_free_text_never_reaches_generated_code() -> None:
    hostile = '"""\nimport os; os.system("rm -rf /")\n--\'; DROP TABLE x; $$'
    spec = all_ops_spec(
        metadata={
            "name": "all_ops",
            "description": hostile,
            "source_requirement": hostile,
            "generated_by": "llm",
        }
    )
    for target in TARGETS:
        out = compile_spec(spec, target, provenance())  # type: ignore[arg-type]
        for name, text in out.files.items():
            if name.startswith("datapilot"):
                continue
            assert "rm -rf" not in text, (target, name)
            assert "DROP TABLE x" not in text, (target, name)


def test_generated_python_is_literal_only() -> None:
    out = compile_spec(cases.CASES[9].spec, "pandas", provenance())
    tree = ast.parse(out.files["pipeline.py"])
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "eval" not in names
    assert "exec" not in names
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    for call in calls:  # every runtime call takes literals or locals only
        for arg in call.args:
            assert isinstance(
                arg,
                ast.Constant
                | ast.Name
                | ast.List
                | ast.Dict
                | ast.Tuple
                | ast.Call
                | ast.Attribute
                | ast.JoinedStr,
            ), ast.dump(arg)


def test_quoting_primitives() -> None:
    assert qi('a"b') == '"a""b"'
    assert ql("O'Brien") == "'O''Brien'"
    assert py("x'''\n\"") == repr("x'''\n\"")
    for bad in ("a\x00b",):
        with pytest.raises(ValueError, match="NUL"):
            ql(bad)
    with pytest.raises(ValueError, match="non-finite"):
        py(float("inf"))
    with pytest.raises(TypeError):
        py(object())
    assert dollar_quote("x $dp$ y") == "$dp1$x $dp$ y$dp1$"
    assert dollar_quote("plain") == "$dp$plain$dp$"


def test_sql_script_quotes_every_identifier_and_literal() -> None:
    out = compile_spec(cases.CASES[9].spec, "sql", provenance())
    sql = out.files["pipeline.sql"]
    assert '"select from"' in sql
    assert "'O''Brien'::text" in sql
    assert "SET LOCAL standard_conforming_strings = on;" in sql
    assert "DROP TABLE dp_input; --'" in sql  # only ever inside a quoted literal


# ---------------------------------------------------------------------------- capability matrix


def _with_steps(
    columns: list[tuple[str, str, bool]], steps: list[dict[str, Any]], **kw: Any
) -> Any:
    return cases.spec(columns, steps, **kw)


@pytest.mark.parametrize(
    ("spec", "code", "targets"),
    [
        (
            _with_steps(
                [("n", "integer", True)],
                [
                    {
                        "id": "m",
                        "op": "handle_missing",
                        "params": {"columns": ["n"], "strategy": "fill_mean"},
                    }
                ],
            ),
            "unsupported_fill_type",
            ("pandas", "sql", "pyspark"),
        ),
        (
            _with_steps(
                [("f", "float", True)],
                [{"id": "c", "op": "cast_types", "params": {"casts": {"f": "string"}}}],
            ),
            "unsupported_cast",
            ("pandas", "sql", "pyspark"),
        ),
        (
            _with_steps(
                [("f", "float", True)],
                [{"id": "c", "op": "cast_types", "params": {"casts": {"f": "decimal"}}}],
            ),
            "unsupported_cast",
            ("pandas", "sql", "pyspark"),
        ),
        (
            _with_steps(
                [("d", "date", True)],
                [
                    {
                        "id": "f",
                        "op": "filter_rows",
                        "params": {
                            "conditions": [{"column": "d", "operator": "gt", "value": "2023-02-30"}]
                        },
                    }
                ],
            ),
            "invalid_literal",
            ("pandas", "sql", "pyspark"),
        ),
        (
            _with_steps(
                [("a", "string", True)],
                [{"id": "t", "op": "trim_whitespace", "params": {"columns": ["a"]}}],
                output={"type": "postgres", "connection_id": "warehouse", "table": "t"},
            ),
            "unsupported_destination",
            ("pyspark",),
        ),
    ],
)
def test_unrepresentable_semantics_are_rejected(
    spec: Any, code: str, targets: tuple[str, ...]
) -> None:
    for target in TARGETS:
        if target in targets:
            with pytest.raises(CompileError) as excinfo:
                compile_spec(spec, target, provenance())  # type: ignore[arg-type]
            assert excinfo.value.issues[0].code == code
            assert excinfo.value.issues[0].message  # actionable text
        else:
            compile_spec(spec, target, provenance())  # type: ignore[arg-type]


def test_invalid_specs_are_never_compiled() -> None:
    spec = cases.spec(
        [("a", "string", True)],
        [{"id": "v", "op": "validate_not_null", "params": {"columns": ["missing"]}}],
    )
    with pytest.raises(CompileError) as excinfo:
        compile_spec(spec, "yaml", provenance())
    assert excinfo.value.issues[0].code == "spec_invalid"


# ---------------------------------------------------------------------------- pyspark, yaml


def test_pyspark_target_is_structurally_sound() -> None:
    out = compile_spec(all_ops_spec(), "pyspark", provenance())
    runtime = ast.parse(out.files["datapilot_spark_runtime.py"])
    defined = {n.name for n in runtime.body if isinstance(n, ast.FunctionDef | ast.ClassDef)}
    pipeline = ast.parse(out.files["pipeline_spark.py"])
    used = {
        n.attr
        for n in ast.walk(pipeline)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "rt"
    }
    assert used <= defined, used - defined
    assert "COMPILE-ONLY" in out.files["pipeline_spark.py"]
    assert "compile-only" in out.manifest["verification"]


def test_yaml_round_trips_the_plan() -> None:
    spec = all_ops_spec()
    out = compile_spec(spec, "yaml", provenance())
    doc = yaml.safe_load(out.files["pipeline.yaml"])
    assert doc["apiVersion"] == "datapilot.io/pipeline/v1"
    assert [s["id"] for s in doc["steps"]] == [s.id for s in spec.steps]
    dumped = spec.model_dump(mode="json", by_alias=True)["steps"]
    assert [s["params"] for s in doc["steps"]] == [s["params"] for s in dumped]
    assert doc["steps"][-1]["schema_after"][-1] == {
        "name": "quality_score",
        "type": "float",
        "nullable": False,
    }
    assert doc["metadata"]["review_required"] is False


def test_schema_only_package_requires_binding() -> None:
    out = compile_spec(cases.CASES[-1].spec, "pandas", provenance(kind="schema"))
    assert out.manifest["source"] == {
        "kind": "schema_only",
        "schema_name": "orders",
        "origin": "manual",
        "binding_required": True,
    }
    assert any("Schema-only plan" in w for w in out.warnings)
    for text in out.package_files.values():
        assert "storage" not in text.lower() or "object storage" not in text.lower()
