"""Planning sources without raw data (Milestone 3, privacy-first planning).

A plan can be built from either a registered dataset (M1 upload, profiled server-side) or a
**schema-only source**: a manually defined schema or a ``datapilot.schema.v1`` metadata file with
column names, types, nullability and optional *aggregate* statistics. Schema-only sources never
contain records or sample values: the models below forbid unknown fields (so ``sample_values`` or
``rows`` are rejected, not ignored) and restrict min/max/mean to numeric and date columns, where
they are aggregates rather than raw values.

Policies can likewise be supplied as short **policy notes** (sanitized text the user pastes)
instead of uploaded documents. Notes are untrusted data: control characters are stripped, length
is capped and they are fenced in the prompt like any retrieved excerpt.

``planning_context`` produces the exact dataset block the model receives plus a field-level
disclosure, used by the context-preview endpoint and recorded in each version's trace.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.pipelines.spec import NUMERIC_TYPES, ColumnName, DataType
from app.pipelines.validation import DatasetSnapshot

SCHEMA_FORMAT = "datapilot.schema.v1"
MAX_SCHEMA_COLUMNS = 500
MAX_POLICY_NOTES = 5
POLICY_NOTE_MAX_CHARS = 2000

SourceKind = Literal["dataset", "schema"]
SchemaOrigin = Literal["manual", "metadata_file"]
SourceName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,119}$")]
_ISO_DATE = re.compile(
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:?\d{2})?)?$"
)
_DATE_TYPES = frozenset({"date", "timestamp"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ColumnStats(_Strict):
    """Aggregate statistics only. No field can hold a record or a categorical sample value."""

    null_pct: float | None = Field(default=None, ge=0, le=100)
    distinct_count: int | None = Field(default=None, ge=0, le=10**12)
    min: float | int | str | None = None
    max: float | int | str | None = None
    mean: float | None = None


class SchemaColumn(_Strict):
    name: ColumnName
    type: DataType
    nullable: bool = True
    description: Annotated[str, StringConstraints(max_length=200)] | None = None
    stats: ColumnStats | None = None

    @model_validator(mode="after")
    def _stats_fit_type(self) -> SchemaColumn:
        stats = self.stats
        if stats is None:
            return self
        bounds = {"min": stats.min, "max": stats.max}
        if stats.mean is not None and self.type not in NUMERIC_TYPES:
            raise ValueError(f"mean is only allowed for numeric columns ('{self.name}')")
        for key, value in bounds.items():
            if value is None:
                continue
            if self.type in NUMERIC_TYPES:
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise ValueError(f"{key} of '{self.name}' must be a number")
            elif self.type in _DATE_TYPES:
                if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
                    raise ValueError(f"{key} of '{self.name}' must be an ISO-8601 date")
            else:
                # min/max of string/boolean columns would be raw values, not aggregates.
                raise ValueError(
                    f"{key} is only allowed for numeric and date columns ('{self.name}')"
                )
        lo, hi = bounds["min"], bounds["max"]
        if lo is not None and hi is not None and type(lo) is type(hi) and lo > hi:  # type: ignore[operator]
            raise ValueError(f"min exceeds max for '{self.name}'")
        return self


class SchemaSourceInput(_Strict):
    """A manually defined schema or a ``datapilot.schema.v1`` metadata file."""

    format: Literal["datapilot.schema.v1"] = "datapilot.schema.v1"
    name: SourceName
    origin: SchemaOrigin = "manual"
    description: Annotated[str, StringConstraints(max_length=500)] | None = None
    row_count: int | None = Field(default=None, ge=0, le=10**13)
    columns: Annotated[list[SchemaColumn], Field(min_length=1, max_length=MAX_SCHEMA_COLUMNS)]

    @field_validator("columns")
    @classmethod
    def _unique_names(cls, columns: list[SchemaColumn]) -> list[SchemaColumn]:
        seen: set[str] = set()
        for column in columns:
            if column.name in seen:
                raise ValueError(f"duplicate column name '{column.name}'")
            seen.add(column.name)
        return columns


def sanitize_text(text: str, max_chars: int) -> str:
    """Drop control/format characters (keeping newlines and tabs), normalise, cap length."""
    normalised = unicodedata.normalize("NFKC", text)
    kept = "".join(ch for ch in normalised if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    collapsed = re.sub(r"[ \t]+", " ", kept)
    collapsed = re.sub(r"\n{3,}", "\n\n", collapsed).strip()
    return collapsed[:max_chars]


class PolicyNoteInput(_Strict):
    title: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    text: Annotated[str, StringConstraints(min_length=1, max_length=POLICY_NOTE_MAX_CHARS)]

    @field_validator("title", "text")
    @classmethod
    def _sanitize(cls, value: str) -> str:
        cleaned = sanitize_text(value, POLICY_NOTE_MAX_CHARS)
        if not cleaned:
            raise ValueError("must not be empty after sanitization")
        return cleaned


PolicyNotes = Annotated[list[PolicyNoteInput], Field(max_length=MAX_POLICY_NOTES)]


# --------------------------------------------------------------------------------------------
# Snapshots
# --------------------------------------------------------------------------------------------


def fingerprint(columns: tuple[tuple[str, str, bool], ...]) -> str:
    return hashlib.sha256(json.dumps(list(columns)).encode("utf-8")).hexdigest()


def schema_snapshot(source: SchemaSourceInput) -> tuple[DatasetSnapshot, dict[str, Any]]:
    columns = tuple((c.name, c.type, c.nullable) for c in source.columns)
    snapshot = DatasetSnapshot(
        dataset_id=None,
        name=source.name,
        columns=columns,
        row_count=source.row_count,
        fingerprint=fingerprint(columns),
        kind="schema",
        origin=source.origin,
    )
    profile: dict[str, Any] = {"columns": {}}
    for column in source.columns:
        info: dict[str, Any] = {}
        if column.stats is not None:
            stats = column.stats.model_dump(exclude_none=True)
            if "distinct_count" in stats:
                stats["distinct"] = stats.pop("distinct_count")
            info.update(stats)
        if column.description:
            info["description"] = column.description
        profile["columns"][column.name] = info
    return snapshot, profile


def snapshot_json(
    snapshot: DatasetSnapshot, source: SchemaSourceInput | None = None
) -> dict[str, Any]:
    """Persisted form. Schema-only versions keep the normalised source so a revision can rebuild
    the exact planning input without any dataset row."""
    doc: dict[str, Any] = {
        "kind": snapshot.kind,
        "dataset_id": snapshot.dataset_id,
        "name": snapshot.name,
        "row_count": snapshot.row_count,
        "columns": [{"name": n, "type": t, "nullable": nl} for n, t, nl in snapshot.columns],
    }
    if source is not None:
        doc["origin"] = source.origin
        doc["source"] = source.model_dump(mode="json", exclude_none=True)
    return doc


# --------------------------------------------------------------------------------------------
# Disclosure: what the configured provider receives
# --------------------------------------------------------------------------------------------

_SENT_PER_COLUMN = ("name", "type", "nullable")
_OPTIONAL_STATS = ("null_pct", "distinct", "min", "max", "mean", "description")
NEVER_SENT = (
    "raw records",
    "sample values",
    "file contents",
    "credentials or connection secrets",
    "data intelligence evidence (record-level checks and statistics computed by DataPilot)",
)


def disclosure(
    snapshot: DatasetSnapshot,
    profile: dict[str, Any],
    *,
    max_columns: int,
    policy_notes: int,
    policy_documents: Literal["all", "selected", "none"],
    policy_max_chars: int,
    provider: str | None,
    model: str | None,
    revision: bool = False,
    mandatory: int = 0,
) -> dict[str, Any]:
    """What a planning run transmits. Accurate by construction for the initial request (the same
    inputs feed ``build_messages``); revisions and corrections add the listed extras."""
    stats = profile.get("columns", {})
    present = sorted(
        {key for info in stats.values() for key in info if key in _OPTIONAL_STATS},
        key=_OPTIONAL_STATS.index,
    )
    return {
        "provider": provider,
        "model": model,
        "source_kind": snapshot.kind,
        "source_name": snapshot.name,
        "row_count_sent": snapshot.row_count is not None,
        "columns_sent": min(len(snapshot.columns), max_columns),
        "columns_omitted": max(0, len(snapshot.columns) - max_columns),
        "column_fields": [*_SENT_PER_COLUMN, *present],
        "policy_notes": policy_notes,
        "policy_documents": policy_documents,
        "policy_max_chars": policy_max_chars,
        "also_sent": [
            "requirement text",
            "allowlisted operation catalogue and output contract",
            "your clarification answers, recommendation decisions and explicit column "
            "instructions (column names and chosen actions only), when there are any",
            *(
                [
                    "revision instruction",
                    "previous plan JSON (steps, schema, requirement and cited policy excerpts)",
                ]
                if revision
                else []
            ),
            *([f"{mandatory} mandatory policy-backed step(s) to keep"] if mandatory else []),
            "on correction attempts: validator feedback (codes, paths, column names) and the "
            "model's own previous output",
        ],
        "never_sent": list(NEVER_SENT),
        "caveat": "Schema-only mode avoids sending records, but column names, descriptions, "
        "statistics, the requirement and policy text are sent and may themselves be "
        "confidential. Suspected credentials are rejected or redacted on a best-effort basis.",
    }
