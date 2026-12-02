"""Shared compiler fixtures: a spec exercising all 11 operations and a tricky input CSV."""

from __future__ import annotations

from typing import Any

from app.compiler.analysis import COMPILER_VERSION
from app.compiler.render import Provenance
from app.pipelines.spec import PipelineSpec

COLUMNS = [
    ("id", "integer", False),
    ("name", "string", True),
    ("email", "string", True),
    ("amount", "string", True),
    ("score", "float", True),
    ("joined", "string", True),
    ("active", "boolean", True),
    ("country", "string", True),
]


def all_ops_spec(**overrides: Any) -> PipelineSpec:
    doc: dict[str, Any] = {
        "metadata": {"name": "all_ops", "source_requirement": "r", "generated_by": "llm"},
        "source": {"type": "csv", "dataset_id": "00000000-0000-4000-8000-000000000001"},
        "schema": {"columns": [{"name": n, "type": t, "nullable": nl} for n, t, nl in COLUMNS]},
        "steps": [
            {
                "id": "trim",
                "op": "trim_whitespace",
                "params": {"columns": ["name", "email", "country"]},
            },
            {
                "id": "types",
                "op": "cast_types",
                "params": {
                    "casts": {"amount": "decimal", "joined": "date"},
                    "on_error": "reject_row",
                },
            },
            {
                "id": "fill_email",
                "op": "handle_missing",
                "params": {
                    "columns": ["email"],
                    "strategy": "fill_constant",
                    "value": "unknown@x.io",
                },
            },
            {
                "id": "fill_score",
                "op": "handle_missing",
                "params": {"columns": ["score"], "strategy": "fill_median"},
            },
            {
                "id": "dedupe",
                "op": "remove_duplicates",
                "params": {"subset": ["id"], "keep": "first"},
            },
            {
                "id": "where",
                "op": "filter_rows",
                "params": {
                    "conditions": [
                        {"column": "country", "operator": "in", "value": ["DE", "FR", "US"]},
                        {"column": "joined", "operator": "gte", "value": "2023-01-01"},
                    ],
                    "combine": "and",
                },
            },
            {"id": "named", "op": "validate_not_null", "params": {"columns": ["name"]}},
            {
                "id": "amount_ok",
                "op": "validate_range",
                "params": {"column": "amount", "min": 0, "max": 1000},
            },
            {"id": "unique_email", "op": "validate_unique", "params": {"columns": ["email"]}},
            {
                "id": "active_only",
                "op": "validate_allowed_values",
                "params": {"column": "active", "values": [True]},
            },
            {
                "id": "ren",
                "op": "rename_columns",
                "params": {"mapping": {"score": "quality_score"}},
            },
            {
                "id": "pick",
                "op": "select_columns",
                "params": {"columns": ["id", "name", "email", "amount", "joined", "quality_score"]},
            },
        ],
        "output": {"type": "managed_dataset", "dataset_name": "clean"},
        "quality": {"max_rejected_ratio": 0.7, "rejected_rows_output": True},
    }
    doc.update(overrides)
    return PipelineSpec.model_validate(doc)


INPUT_CSV = (
    "id,name,email,amount,score,joined,active,country\n"
    "1,  Alice ,a@x.io,10.50,1.5,2023-05-01,true,DE\n"  # 1 kept (trimmed)
    "2,Bob,NA,20,,2023-06-01,True,FR\n"  # 2 kept: email filled, score median
    "3,Carl,c@x.io,abc,3.0,2023-01-10,true,US\n"  # 3 rejected: amount not decimal
    "4,Dana,d@x.io,5,2.0,2023-02-30,true,US\n"  # 4 rejected: invalid date
    "5,Eve,e@x.io,-1,2.5,2023-03-03,true,DE\n"  # 5 rejected: amount out of range
    "1,Alice2,a2@x.io,1,1.0,2023-05-01,true,DE\n"  # 6 dropped: duplicate id (keep first)
    "7,Finn,f@x.io,7,4.0,2022-12-31,true,DE\n"  # 7 filtered out: joined before 2023
    "8,Gus,g@x.io,8,4.5,2023-07-07,true,UK\n"  # 8 filtered out: country
    "9,,i@x.io,9,5.0,2023-08-08,true,FR\n"  # 9 rejected: name null after trim? ('' token)
    "10,Hal,dup@x.io,10,5.5,2023-09-09,true,FR\n"  # 10 rejected: duplicate email
    "11,Ian,dup@x.io,11,6.0,2023-09-10,true,FR\n"  # 11 rejected: duplicate email
    "12,Jo,j@x.io,12,6.5,2023-10-10,false,US\n"  # 12 rejected: active not allowed
    "x13,Kim,k@x.io,13,7.0,2023-11-11,true,US\n"  # 13 rejected at input: id not integer
)

EXPECTED_OUTPUT = [
    {
        "id": "1",
        "name": "Alice",
        "email": "a@x.io",
        "amount": "10.50",
        "joined": "2023-05-01",
        "quality_score": 1.5,
    },
    {
        "id": "2",
        "name": "Bob",
        "email": "unknown@x.io",
        "amount": "20",
        "joined": "2023-06-01",
        "quality_score": 4.5,
    },  # median of the 9 present scores at that step
]
EXPECTED_REJECTED = {
    3: ("types", "cannot cast amount to decimal"),
    4: ("types", "cannot cast joined to date"),
    5: ("amount_ok", "amount out of range"),
    9: ("named", "null in name"),
    10: ("unique_email", "duplicate email"),
    11: ("unique_email", "duplicate email"),
    12: ("active_only", "active not allowed"),
    13: ("input", "invalid integer in column id"),
}


def provenance(requires_review: bool = False, kind: str = "dataset") -> Provenance:
    return Provenance(
        pipeline_id="11111111-2222-4333-8444-555555555555",
        version=3,
        spec_hash="0" * 64,
        compiler_version=COMPILER_VERSION,
        requires_review=requires_review,
        source_kind=kind,
    )
