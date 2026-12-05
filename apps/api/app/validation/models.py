"""Structured requirement / policy constraints and validation results (M5)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ConstraintKind = Literal[
    "drop_column",
    "keep_column",
    "prohibited_column",
    "output_columns",
    "rename",
    "cast",
    "filter",
    "not_null",
    "range",
    "allowed_values",
    "unique",
    "dedupe",
    "trim",
    "fill_missing",
    "failure_policy",
    "rejected_operation",
    "accepted_operation",
    "preserve_values",
    "preserve_rows",
    "preserve_steps",
    "step_order",
    "cast_on_error",
    "prohibited_operation",
    "output_name",
    "unparsed",
]
Source = Literal["requirement", "instruction", "clarification", "decision", "policy", "baseline"]
Modality = Literal["requested", "mandatory", "recommendation", "exception", "ambiguous"]
CoverageStatus = Literal[
    "satisfied", "partially_satisfied", "violated", "ambiguous", "unsupported", "not_verifiable"
]
Severity = Literal["blocking", "review", "warning", "info"]


class Constraint(BaseModel):
    """One machine-checkable reading of a requirement, decision or policy statement. A
    candidate interpretation, never business truth: ``text`` is the supporting clause."""

    id: str
    kind: ConstraintKind
    columns: list[str] = []
    params: dict[str, Any] = {}
    text: str = Field(default="", max_length=400)
    source: Source
    source_ref: str | None = None  # P1 / S1 / decision id / baseline version
    modality: Modality = "requested"
    extraction: Literal["deterministic"] = "deterministic"
    ambiguity: str | None = None


class CoverageItem(BaseModel):
    constraint: Constraint
    status: CoverageStatus
    evidence: list[str] = []  # step ids (or "output", "quality")
    message: str
    code: str | None = None  # e.g. incorrect_type, missing_filter_boundary
    suggestion: str | None = None  # a revision instruction the user may send


class Issue(BaseModel):
    """A validation finding. ``severity``: blocking (proven error), review (needs a human),
    warning (potential risk), info."""

    layer: Literal[
        "structural", "requirements", "policy", "semantic", "synthetic", "targets", "integrity"
    ]
    severity: Severity
    code: str
    message: str
    path: str | None = None
    evidence: dict[str, Any] = {}
    suggestion: str | None = None
