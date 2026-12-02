"""Semantic fixtures shared by the pandas execution tests and the PostgreSQL cross-target tests.

Each case: a spec, an input CSV, and the expected output (canonical text; floats as floats),
rejections ({input_row: (step_id, reason)}) or failing step. Expectations are written by hand
from the documented semantics, never from a target's output.
"""

from __future__ import annotations

import datetime as dt
import decimal
from dataclasses import dataclass, field
from typing import Any

from app.compiler.runtime.pandas_runtime import format_value
from app.pipelines.spec import PipelineSpec
from tests.compiler import fixtures


def spec(
    columns: list[tuple[str, str, bool]], steps: list[dict[str, Any]], **extra: Any
) -> PipelineSpec:
    doc: dict[str, Any] = {
        "metadata": {"name": "case", "source_requirement": "r", "generated_by": "llm"},
        "source": {"type": "csv", "dataset_id": "00000000-0000-4000-8000-000000000002"},
        "schema": {"columns": [{"name": n, "type": t, "nullable": nl} for n, t, nl in columns]},
        "steps": steps,
        "output": {"type": "managed_dataset", "dataset_name": "out"},
        "quality": {"max_rejected_ratio": 1.0, "rejected_rows_output": True},
    }
    doc.update(extra)
    return PipelineSpec.model_validate(doc)


@dataclass
class Case:
    name: str
    spec: PipelineSpec
    csv: str
    output: list[dict[str, Any]] = field(default_factory=list)
    rejected: dict[int, tuple[str, str]] = field(default_factory=dict)
    failure_step: str | None = None
    encoding: str = "utf-8"
    ordered: bool = True


S = ("s", "string", True)
CASES: list[Case] = [
    Case(
        "all_ops",
        fixtures.all_ops_spec(),
        fixtures.INPUT_CSV,
        fixtures.EXPECTED_OUTPUT,
        fixtures.EXPECTED_REJECTED,
    ),
    Case(
        "dedupe_keep_last_full_row",
        spec(
            [("k", "string", True), ("v", "integer", True)],
            [
                {"id": "d1", "op": "remove_duplicates", "params": {"subset": None}},
                {
                    "id": "d2",
                    "op": "remove_duplicates",
                    "params": {"subset": ["k"], "keep": "last"},
                },
            ],
        ),
        "k,v\na,1\na,1\nb,2\na,3\n,4\n,5\n",
        [{"k": "b", "v": "2"}, {"k": "a", "v": "3"}, {"k": None, "v": "5"}],
    ),
    Case(
        "filter_null_semantics",
        spec(
            [("c", "string", True), ("n", "integer", True)],
            [
                {
                    "id": "f",
                    "op": "filter_rows",
                    "params": {
                        "conditions": [
                            {"column": "c", "operator": "ne", "value": "x"},
                            {"column": "n", "operator": "is_null"},
                        ],
                        "combine": "or",
                    },
                },
                {
                    "id": "g",
                    "op": "filter_rows",
                    "params": {"conditions": [{"column": "n", "operator": "not_in", "value": [9]}]},
                },
            ],
        ),
        "c,n\nx,1\n,2\ny,3\nx,\nNA,9\nz,9\n",
        # row1 x≠x false, n not null -> out; row2 c null -> ne false, n=2 -> out;
        # row3 kept; row4 n null -> kept by f, then g: null NOT IN -> false -> out
        [{"c": "y", "n": "3"}],
    ),
    Case(
        "fills_mode_mean_constant",
        spec(
            [
                ("m", "string", True),
                ("f", "float", True),
                ("d", "date", True),
                ("i", "integer", True),
            ],
            [
                {
                    "id": "mode",
                    "op": "handle_missing",
                    "params": {"columns": ["m", "i"], "strategy": "fill_mode"},
                },
                {
                    "id": "mean",
                    "op": "handle_missing",
                    "params": {"columns": ["f"], "strategy": "fill_mean"},
                },
                {
                    "id": "const",
                    "op": "handle_missing",
                    "params": {
                        "columns": ["d"],
                        "strategy": "fill_constant",
                        "value": "2024-02-29",
                    },
                },
            ],
        ),
        "m,f,d,i\nb,1.0,2024-01-01,2\na,2.0,,2\nb,,2024-01-03,3\na,3.5,2024-01-04,3\n,,,\n",
        [
            {"m": "b", "f": 1.0, "d": "2024-01-01", "i": "2"},
            {"m": "a", "f": 2.0, "d": "2024-02-29", "i": "2"},
            {"m": "b", "f": 6.5 / 3, "d": "2024-01-03", "i": "3"},
            {"m": "a", "f": 3.5, "d": "2024-01-04", "i": "3"},
            {"m": "a", "f": 6.5 / 3, "d": "2024-02-29", "i": "2"},  # ties -> smallest value
        ],
    ),
    Case(
        "casts",
        spec(
            [
                ("a", "string", True),
                ("b", "integer", True),
                ("c", "float", True),
                ("t", "string", True),
                ("flag", "boolean", True),
            ],
            [
                {
                    "id": "c1",
                    "op": "cast_types",
                    "params": {"casts": {"a": "integer", "c": "integer"}, "on_error": "set_null"},
                },
                {
                    "id": "c2",
                    "op": "cast_types",
                    "params": {
                        "casts": {"b": "boolean", "t": "timestamp"},
                        "on_error": "reject_row",
                    },
                },
                {
                    "id": "c3",
                    "op": "cast_types",
                    "params": {"casts": {"flag": "integer", "t": "date", "b": "string"}},
                },
            ],
        ),
        "a,b,c,t,flag\n 42 ,1,3.0,2024-01-02T03:04:05.5,true\nx,0,3.5,2024-01-02 00:00:00,false\n"
        "7,2,1.0,2024-01-02 00:00:00,true\n8,1,2.0,2024-13-01 00:00:00,true\n",
        [
            {"a": "42", "b": "true", "c": "3", "t": "2024-01-02", "flag": "1"},
            {"a": None, "b": "false", "c": None, "t": "2024-01-02", "flag": "0"},
        ],
        {3: ("c2", "cannot cast b to boolean"), 4: ("c2", "cannot cast t to timestamp")},
    ),
    Case(
        "fail_pipeline_validation",
        spec(
            [("x", "integer", True)],
            [
                {
                    "id": "nn",
                    "op": "validate_not_null",
                    "params": {"columns": ["x"], "on_failure": "fail_pipeline"},
                }
            ],
        ),
        "x\n1\n\n3\n",
        failure_step="nn",
    ),
    Case(
        "fail_pipeline_cast",
        spec(
            [("x", "string", True)],
            [
                {
                    "id": "cx",
                    "op": "cast_types",
                    "params": {"casts": {"x": "integer"}, "on_error": "fail_pipeline"},
                }
            ],
        ),
        "x\n1\nnope\n",
        failure_step="cx",
    ),
    Case(
        "unique_range_allowed",
        spec(
            [("k", "string", True), ("v", "float", True), ("s", "string", True)],
            [
                {"id": "u", "op": "validate_unique", "params": {"columns": ["k"]}},
                {
                    "id": "r",
                    "op": "validate_range",
                    "params": {"column": "v", "min": 0, "max": 10, "inclusive": False},
                },
                {
                    "id": "al",
                    "op": "validate_allowed_values",
                    "params": {"column": "s", "values": ["ok"]},
                },
            ],
        ),
        "k,v,s\na,5,ok\na,6,ok\n,1,ok\n,2,\nb,0,ok\nc,10,ok\nd,9.5,bad\ne,,ok\n",
        [
            {"k": None, "v": 1.0, "s": "ok"},
            {"k": None, "v": 2.0, "s": None},
            {"k": "e", "v": None, "s": "ok"},
        ],
        {
            1: ("u", "duplicate k"),
            2: ("u", "duplicate k"),
            5: ("r", "v out of range"),
            6: ("r", "v out of range"),
            7: ("al", "s not allowed"),
        },
    ),
    Case(
        "quality_threshold",
        spec(
            [("x", "integer", True)],
            [{"id": "nn", "op": "validate_not_null", "params": {"columns": ["x"]}}],
            quality={"max_rejected_ratio": 0.25, "rejected_rows_output": True},
        ),
        "x\n1\n\n\n4\n",
        failure_step="quality",
    ),
    Case(
        "hostile_names_and_literals",
        spec(
            [("select from", "string", True), ("Weird_Col", "string", True)],
            [
                {
                    "id": "fill",
                    "op": "handle_missing",
                    "params": {
                        "columns": ["Weird_Col"],
                        "strategy": "fill_constant",
                        "value": "x'y\"z\\'; DROP TABLE dp_input; --",
                    },
                },
                {
                    "id": "keep",
                    "op": "validate_allowed_values",
                    "params": {
                        "column": "select from",
                        "values": [
                            "O'Brien",
                            "$$",
                            "$dp$",
                            "a\\'); DROP TABLE dp_input; --",
                            "line\nbreak",
                            "é€",
                        ],
                    },
                },
                {
                    "id": "ren",
                    "op": "rename_columns",
                    "params": {"mapping": {"select from": "where x"}},
                },
            ],
        ),
        "select from,Weird_Col\nO'Brien,\n$$,a\n$dp$,b\n\"a\\'); DROP TABLE dp_input; --\",c\n"
        '"line\nbreak",d\né€,e\n"""",f\n',
        [
            {"where x": "O'Brien", "Weird_Col": "x'y\"z\\'; DROP TABLE dp_input; --"},
            {"where x": "$$", "Weird_Col": "a"},
            {"where x": "$dp$", "Weird_Col": "b"},
            {"where x": "a\\'); DROP TABLE dp_input; --", "Weird_Col": "c"},
            {"where x": "line\nbreak", "Weird_Col": "d"},
            {"where x": "é€", "Weird_Col": "e"},
        ],
        {7: ("keep", "select from not allowed")},
    ),
    Case(
        "decimal_schema_only",
        spec(
            [("price", "decimal", True), ("qty", "decimal", True)],
            [
                {"id": "pos", "op": "validate_range", "params": {"column": "price", "min": 0.5}},
                {"id": "q", "op": "cast_types", "params": {"casts": {"qty": "integer"}}},
                {
                    "id": "f",
                    "op": "filter_rows",
                    "params": {
                        "conditions": [{"column": "price", "operator": "lt", "value": 100.25}]
                    },
                },
            ],
            source={"type": "schema_only", "schema_name": "orders", "origin": "manual"},
        ),
        "price,qty\n1.50,2\n0.25,1\n100.250,3.0\n2e1,2.5\n",
        [{"price": "1.50", "qty": "2"}],
        {2: ("pos", "price out of range"), 4: ("q", "cannot cast qty to integer")},
    ),
]


# --------------------------------------------------------------------------- normalisation


def canonical(value: Any, type_: str) -> Any:
    """A target's output value -> the canonical form used in expectations."""
    if value is None or value == "":
        return None
    if type_ == "float":
        return float(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool | int | decimal.Decimal | dt.date):
        return format_value(value)
    return str(value)


def normalise(rows: list[dict[str, Any]], types: dict[str, str]) -> list[dict[str, Any]]:
    return [{k: canonical(v, types[k]) for k, v in row.items()} for row in rows]


def assert_rows(
    actual: list[dict[str, Any]], expected: list[dict[str, Any]], ordered: bool
) -> None:
    def key(row: dict[str, Any]) -> tuple[str, ...]:
        return tuple(repr(row[k]) for k in sorted(row))

    a = actual if ordered else sorted(actual, key=key)
    e = expected if ordered else sorted(expected, key=key)
    assert len(a) == len(e), (a, e)
    for got, want in zip(a, e, strict=True):
        assert got.keys() == want.keys(), (got, want)
        for k in want:
            if isinstance(want[k], float):
                assert got[k] is not None, (k, got, want)
                assert abs(got[k] - want[k]) <= 1e-12 * max(1, abs(want[k])), (k, got, want)
            else:
                assert got[k] == want[k], (k, got, want)
