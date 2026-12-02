"""PipelineSpec contract and deterministic schema-flow validation (no LLM, no database)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from pydantic import ValidationError

from app.pipelines.prompts import parse_draft
from app.pipelines.sources import PolicyNoteInput, SchemaSourceInput, schema_snapshot
from app.pipelines.spec import PipelineSpec, PolicyReference, SourceBindingError, bound_dataset_id
from app.pipelines.validation import DatasetSnapshot, has_errors, output_columns, validate_spec

DATASET_ID = "6f1c0000-0000-4000-8000-000000000001"
SNAPSHOT = DatasetSnapshot(
    dataset_id=DATASET_ID,
    name="transactions",
    columns=(
        ("transaction_id", "string", False),
        ("customer_id", "string", True),
        ("amount", "string", True),
        ("quantity", "integer", True),
        ("created", "timestamp", True),
    ),
    row_count=10,
    fingerprint="f",
)


def spec(steps: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "spec_version": "1.0",
        "metadata": {
            "name": "clean_transactions",
            "source_requirement": "clean it",
            "generated_by": "llm",
        },
        "source": {"type": "csv", "dataset_id": DATASET_ID},
        "schema": {
            "columns": [{"name": n, "type": t, "nullable": nl} for n, t, nl in SNAPSHOT.columns]
        },
        "steps": steps,
        "output": {"type": "managed_dataset", "dataset_name": "clean"},
    }
    doc.update(overrides)
    return doc


def findings(steps: list[dict[str, Any]], **overrides: Any) -> list[tuple[str, str]]:
    model = PipelineSpec.model_validate(spec(steps, **overrides))
    return [
        (f.code, f.path)
        for f in validate_spec(model, SNAPSHOT, allowed_connections=["warehouse"])
        if f.severity == "error"
    ]


VALID_STEPS: list[dict[str, Any]] = [
    {"id": "dedupe", "op": "remove_duplicates", "params": {"subset": ["transaction_id"]}},
    {
        "id": "fill_customer",
        "op": "handle_missing",
        "params": {"columns": ["customer_id"], "strategy": "fill_constant", "value": "UNKNOWN"},
    },
    {"id": "cast_amount", "op": "cast_types", "params": {"casts": {"amount": "decimal"}}},
    {"id": "amount_range", "op": "validate_range", "params": {"column": "amount", "min": 0}},
    {"id": "ids", "op": "validate_not_null", "params": {"columns": ["transaction_id"]}},
    {"id": "rename", "op": "rename_columns", "params": {"mapping": {"amount": "amount_usd"}}},
    {
        "id": "keep",
        "op": "select_columns",
        "params": {"columns": ["transaction_id", "customer_id", "amount_usd"]},
    },
]


def test_valid_spec_and_schema_flow() -> None:
    model = PipelineSpec.model_validate(spec(VALID_STEPS))
    assert findings(VALID_STEPS) == []
    out = output_columns(model, SNAPSHOT)
    assert list(out) == ["transaction_id", "customer_id", "amount_usd"]
    assert out["amount_usd"].type == "decimal"
    assert out["customer_id"].nullable is False  # filled
    assert len(model.content_hash()) == 64
    assert model.content_hash() == PipelineSpec.model_validate(spec(VALID_STEPS)).content_hash()


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        # renamed column cannot be referenced by its old name later
        (
            [
                {"id": "r", "op": "rename_columns", "params": {"mapping": {"amount": "amt"}}},
                {"id": "v", "op": "validate_not_null", "params": {"columns": ["amount"]}},
            ],
            ("unknown_column", "steps[1].params.columns[0]"),
        ),
        # removed column cannot be referenced later
        (
            [
                {"id": "s", "op": "select_columns", "params": {"columns": ["transaction_id"]}},
                {"id": "d", "op": "remove_duplicates", "params": {"subset": ["customer_id"]}},
            ],
            ("unknown_column", "steps[1].params.subset[0]"),
        ),
        (
            [{"id": "x", "op": "trim_whitespace", "params": {"columns": ["nope"]}}],
            ("unknown_column", "steps[0].params.columns[0]"),
        ),
        # numeric validation on a string column without a cast first
        (
            [{"id": "x", "op": "validate_range", "params": {"column": "amount", "max": 5}}],
            ("type_mismatch", "steps[0].params.column"),
        ),
        (
            [
                {
                    "id": "x",
                    "op": "handle_missing",
                    "params": {"columns": ["customer_id"], "strategy": "fill_mean"},
                }
            ],
            ("strategy_type_mismatch", "steps[0].params.strategy"),
        ),
        (
            [
                {
                    "id": "x",
                    "op": "handle_missing",
                    "params": {
                        "columns": ["quantity"],
                        "strategy": "fill_constant",
                        "value": "zero",
                    },
                }
            ],
            ("value_type_mismatch", "steps[0].params.value"),
        ),
        (
            [{"id": "x", "op": "cast_types", "params": {"casts": {"created": "boolean"}}}],
            ("illegal_cast", "steps[0].params.casts.created"),
        ),
        (
            [{"id": "x", "op": "trim_whitespace", "params": {"columns": ["quantity"]}}],
            ("type_mismatch", "steps[0].params.columns"),
        ),
        (
            [
                {
                    "id": "x",
                    "op": "filter_rows",
                    "params": {
                        "conditions": [{"column": "customer_id", "operator": "gt", "value": "a"}]
                    },
                }
            ],
            ("operator_type_mismatch", "steps[0].params.conditions[0].operator"),
        ),
        (
            [
                {
                    "id": "x",
                    "op": "filter_rows",
                    "params": {
                        "conditions": [{"column": "quantity", "operator": "eq", "value": "five"}]
                    },
                }
            ],
            ("value_type_mismatch", "steps[0].params.conditions[0].value"),
        ),
        (
            [{"id": "x", "op": "rename_columns", "params": {"mapping": {"amount": "quantity"}}}],
            ("column_collision", "steps[0].params.mapping.amount"),
        ),
        (
            [
                {
                    "id": "x",
                    "op": "validate_allowed_values",
                    "params": {"column": "quantity", "values": ["a"]},
                }
            ],
            ("value_type_mismatch", "steps[0].params.values"),
        ),
    ],
)
def test_schema_flow_errors(steps: list[dict[str, Any]], expected: tuple[str, str]) -> None:
    assert expected in findings(steps)


def test_cast_then_numeric_validation_is_valid() -> None:
    steps = [
        {"id": "c", "op": "cast_types", "params": {"casts": {"amount": "float"}}},
        {"id": "v", "op": "validate_range", "params": {"column": "amount", "min": 0, "max": 9}},
        {
            "id": "f",
            "op": "handle_missing",
            "params": {"columns": ["amount"], "strategy": "fill_median"},
        },
    ]
    assert findings(steps) == []


def test_swap_rename_is_allowed() -> None:
    steps = [
        {
            "id": "r",
            "op": "rename_columns",
            "params": {
                "mapping": {"customer_id": "transaction_id", "transaction_id": "customer_id"}
            },
        }
    ]
    assert findings(steps) == []


def test_destination_must_be_registered() -> None:
    out = {"type": "postgres", "connection_id": "unknown_db", "table": "t"}
    assert ("destination_not_registered", "output.connection_id") in findings(
        VALID_STEPS, output=out
    )
    ok = {"type": "postgres", "connection_id": "warehouse", "table": "clean_tx"}
    assert findings(VALID_STEPS, output=ok) == []


def test_source_and_schema_must_match_snapshot() -> None:
    errors = findings(
        VALID_STEPS,
        source={"type": "csv", "dataset_id": "other"},
        schema={"columns": [{"name": "transaction_id", "type": "string", "nullable": False}]},
    )
    assert ("dataset_mismatch", "source.dataset_id") in errors
    assert ("schema_mismatch", "schema.columns") in errors


def test_policy_reference_steps_must_exist() -> None:
    ref = {
        "source_id": "S1",
        "document_id": "d",
        "document_name": "Policy",
        "chunk_id": "c",
        "excerpt": "x",
        "requirement": "dedupe",
        "applied_in_steps": ["missing_step"],
    }
    assert ("invalid_policy_step", "policy_references[0].applied_in_steps[0]") in findings(
        VALID_STEPS, policy_references=[ref]
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "x", "op": "run_python", "params": {"code": "import os"}},
        {"id": "x", "op": "execute_sql", "params": {"sql": "DROP TABLE t"}},
        {"id": "x", "op": "select_columns", "params": {"columns": ["a"], "path": "/etc"}},
        {"id": "x", "op": "select_columns", "params": {"columns": []}},
        {"id": "x", "op": "select_columns", "params": {"columns": ["a;DROP"]}},
        {"id": "Bad Id", "op": "select_columns", "params": {"columns": ["a"]}},
        {
            "id": "x",
            "op": "handle_missing",
            "params": {"columns": ["a"], "strategy": "fill_constant"},
        },
        {
            "id": "x",
            "op": "handle_missing",
            "params": {"columns": ["a"], "strategy": "drop_row", "value": 1},
        },
        {"id": "x", "op": "validate_range", "params": {"column": "a"}},
        {"id": "x", "op": "validate_range", "params": {"column": "a", "min": 5, "max": 1}},
        {
            "id": "x",
            "op": "filter_rows",
            "params": {"conditions": [{"column": "a", "operator": "in", "value": 1}]},
        },
        {
            "id": "x",
            "op": "filter_rows",
            "params": {"conditions": [{"column": "a", "operator": "is_null", "value": 1}]},
        },
        {
            "id": "x",
            "op": "filter_rows",
            "params": {"conditions": [{"column": "a", "operator": "regex", "value": ".*"}]},
        },
        {"id": "x", "op": "cast_types", "params": {"casts": {"a": "object"}}},
        {"id": "x", "op": "rename_columns", "params": {"mapping": {"a": "c", "b": "c"}}},
        {"id": "x", "op": "select_columns", "params": {"columns": ["a", "a"]}},
    ],
)
def test_spec_model_rejects_unsafe_or_invalid_steps(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate(spec([bad]))


@pytest.mark.parametrize(
    "overrides",
    [
        {"unexpected": 1},
        {"spec_version": "2.0"},
        {"output": {"type": "s3", "path": "/srv/x"}},
        {"output": {"type": "postgres", "connection_id": "w", "table": "t; drop"}},
        {"output": {"type": "managed_dataset", "dataset_name": "../escape"}},
        {"source": {"type": "csv", "dataset_id": "x", "path": "/etc/passwd"}},
        {"execution": {"timeout_seconds": 999999}},
    ],
)
def test_spec_document_level_rejections(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate(spec(VALID_STEPS, **overrides))


def test_duplicate_step_ids_and_size_limits() -> None:
    with pytest.raises(ValidationError, match="step ids"):
        PipelineSpec.model_validate(spec([VALID_STEPS[0], VALID_STEPS[0]]))
    too_many = [
        {"id": f"s{i}", "op": "trim_whitespace", "params": {"columns": ["customer_id"]}}
        for i in range(101)
    ]
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate(spec(too_many))


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("not json at all", "invalid_json"),
        ("[1, 2]", "invalid_json"),
        (
            '{"status": "plan", "steps": [{"id": "x", "op": "run_shell", "params": {}}]}',
            "unsupported_operation",
        ),
        ('{"status": "plan", "evil": true}', "schema_violation"),
    ],
)
def test_parse_draft_reports_malformed_output(content: str, code: str) -> None:
    draft, problems = parse_draft(content)
    assert draft is None
    assert problems[0].code == code
    assert has_errors(problems)


def test_parse_draft_accepts_fenced_json() -> None:
    draft, problems = parse_draft(
        'Here:\n```json\n{"status": "clarification_required", '
        '"clarification_questions": ["Which table?"]}\n```'
    )
    assert problems == []
    assert draft is not None
    assert draft.clarification_questions == ["Which table?"]


# ---------------------------------------------------------------------------- schema-only sources


def _ref(**overrides: object) -> dict[str, object]:
    ref: dict[str, object] = {
        "source_id": "S1",
        "document_id": "d",
        "chunk_id": "c",
        "document_name": "Policy",
        "excerpt": "e",
        "requirement": "r",
    }
    ref.update(overrides)
    return ref


def test_policy_reference_origin_rules() -> None:
    assert PolicyReference.model_validate(_ref()).origin == "document"
    provided = _ref(source_id="P1", origin="provided", document_id=None, chunk_id=None)
    assert PolicyReference.model_validate(provided).document_id is None
    for bad in (
        _ref(source_id="P1"),  # P id claimed as a document
        _ref(origin="provided", document_id=None, chunk_id=None),  # S id as a note
        _ref(source_id="P1", origin="provided"),  # note with document ids
        _ref(chunk_id=None),  # document without chunk
        _ref(source_id="X1"),
    ):
        with pytest.raises(ValidationError):
            PolicyReference.model_validate(bad)


def test_schema_only_source_validates_against_schema_snapshot() -> None:
    schema = SchemaSourceInput.model_validate(
        {"name": "orders", "columns": [{"name": "amount", "type": "float"}]}
    )
    snapshot, _ = schema_snapshot(schema)
    assert snapshot.kind == "schema"
    assert snapshot.dataset_id is None
    doc: dict[str, Any] = {
        "metadata": {"name": "p_one", "source_requirement": "r", "generated_by": "llm"},
        "source": {"type": "schema_only", "schema_name": "orders", "origin": "manual"},
        "schema": {"columns": [{"name": "amount", "type": "float", "nullable": True}]},
        "steps": [
            {"id": "a", "op": "validate_range", "params": {"column": "amount", "min": 0}},
            {"id": "b", "op": "validate_not_null", "params": {"columns": ["total"]}},
        ],
        "output": {"type": "managed_dataset", "dataset_name": "out"},
    }
    spec = PipelineSpec.model_validate(doc)
    codes = {f.code: f.severity for f in validate_spec(spec, snapshot, allowed_connections=[])}
    assert codes == {"schema_only_source": "warning", "unknown_column": "error"}
    with pytest.raises(SourceBindingError):
        bound_dataset_id(spec)
    # A schema-only spec cannot be validated against a registered dataset (and vice versa).
    as_dataset = replace(snapshot, kind="dataset", dataset_id="ds")
    findings = validate_spec(spec, as_dataset, allowed_connections=[])
    assert any(f.code == "source_mismatch" for f in findings)
    # Schema-only sources carry no location: a path or dataset id is rejected.
    for extra in ({"dataset_id": "x"}, {"path": "/etc/passwd"}):
        with pytest.raises(ValidationError):
            PipelineSpec.model_validate({**doc, "source": {**doc["source"], **extra}})


def test_policy_note_sanitization() -> None:
    note = PolicyNoteInput(title=" T​ ", text="a\x00b‮ c\n\n\n\nd")
    assert note.title == "T"
    assert note.text == "ab c\n\nd"
    with pytest.raises(ValidationError):
        PolicyNoteInput(title="t", text="\x00\x01")


def test_one_source_may_back_several_requirements() -> None:
    snapshot, _ = schema_snapshot(
        SchemaSourceInput.model_validate(
            {"name": "o", "columns": [{"name": "amount", "type": "float"}]}
        )
    )
    ref = _ref(applied_in_steps=["a"])
    doc: dict[str, Any] = {
        "metadata": {"name": "p_one", "source_requirement": "r", "generated_by": "llm"},
        "source": {"type": "schema_only", "schema_name": "o", "origin": "manual"},
        "schema": {"columns": [{"name": "amount", "type": "float", "nullable": True}]},
        "steps": [{"id": "a", "op": "validate_range", "params": {"column": "amount", "min": 0}}],
        "output": {"type": "managed_dataset", "dataset_name": "out"},
        "policy_references": [ref, {**ref, "requirement": "other"}],
    }
    codes = [
        f.code
        for f in validate_spec(PipelineSpec.model_validate(doc), snapshot, allowed_connections=[])
    ]
    assert "duplicate_policy_reference" not in codes
    doc["policy_references"] = [ref, ref]
    codes = [
        f.code
        for f in validate_spec(PipelineSpec.model_validate(doc), snapshot, allowed_connections=[])
    ]
    assert "duplicate_policy_reference" in codes
