"""Authorization of consequential model-proposed steps (M5 refinement).

The model proposes; code decides what it may apply. A step that changes stored values (a type
conversion, a fill) or removes rows (validation, filter, deduplication) is applied only when a
requirement, revision instruction, clarification answer, policy statement, accepted decision or
the previous version's policy-backed constraint supports it. A broad phrase such as "improve
data types where appropriate" names no column, so it authorizes no conversion: those become
recommendation questions instead (M4.1). Unsupported parts are withheld and reported as
warnings, never silently applied.

Matching is deliberately lenient (a sentence that names the column, by full name or a
distinctive name part, together with an operation word is enough): its job is to stop invented
operations, while M5 (``app.validation``) checks precisely what was applied.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter

from app.pipelines.spec import Step
from app.pipelines.validation import DatasetSnapshot, Finding
from app.validation.extract import mentions, sentences

STEP: TypeAdapter[Any] = TypeAdapter(Step)

_ROW_WORDS = re.compile(
    r"\b(?:reject\w*|valid\w*|invalid|must|shall|required|mandatory|null|nulls|missing|blank|"
    r"empty|negative|positive|range|between|greater|less|more|fewer|above|below|under|over|"
    r"exceed\w*|at\s+least|at\s+most|zero|allowed|permitted|one\s+of|unique|duplicat\w*|"
    r"filter\w*|only|exclude\w*|remove\w*|drop\w*|discard\w*|keep|before|after|since|until|"
    r"not)\b",
    re.I,
)
_CAST_WORDS = re.compile(
    r"\b(?:cast\w*|convert\w*|parse\w*|types?|typed|dates?|timestamps?|datetimes?|numeric|"
    r"numbers?|decimals?|integers?|ints?|floats?|booleans?|strings?|text)\b",
    re.I,
)
_FILL_WORDS = re.compile(r"\b(?:fill\w*|imput\w*|replac\w*|default\w*|substitut\w*)\b", re.I)
_DEDUPE_WORDS = re.compile(r"\b(?:dedup\w*|de-dup\w*|duplicat\w*|unique|once)\b", re.I)
_GENERIC_PARTS = {
    "id",
    "ids",
    "date",
    "name",
    "type",
    "code",
    "value",
    "data",
    "and",
    "the",
    "col",
    "num",
    "no",
}

_ROW_OPS = {
    "validate_not_null",
    "validate_range",
    "validate_allowed_values",
    "validate_unique",
    "filter_rows",
}


@dataclass
class Scope:
    """What the texts support: per operation family, the columns a sentence names."""

    rows: set[str] = field(default_factory=set)
    casts: set[str] = field(default_factory=set)
    fills: set[str] = field(default_factory=set)
    dedupe: bool = False
    protected: set[str] = field(default_factory=set)  # step ids built or approved by code/user
    backed: set[tuple[str, str]] = field(default_factory=set)  # (op, column) from a baseline
    text: str = ""  # all supporting text, for literal values a filter uses


def _singular(word: str) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith(("sses", "xes", "zes", "ches", "shes")):
        return w[:-2]
    return w[:-1] if w.endswith("s") and not w.endswith("ss") else w


def _parts(name: str) -> set[str]:
    raw = re.split(r"[_\s]+|(?<=[a-z])(?=[A-Z])", name)
    return {_singular(p) for p in raw if len(p) >= 3} - _GENERIC_PARTS


def _named(sentence: str, names: Sequence[str]) -> set[str]:
    found = {n for _, n in mentions(sentence, names)}
    words = {_singular(w) for w in re.findall(r"[A-Za-z]{3,}", sentence)}
    for name in names:
        parts = _parts(name)
        if parts and parts <= words:  # every distinctive part: "unit price" -> Unit_Price
            found.add(name)
        if _head(name) in words:  # the head noun: "negative amounts" -> Sales_Amount
            found.add(name)
    return found


def _head(name: str) -> str | None:
    raw = [p for p in re.split(r"[_\s]+|(?<=[a-z])(?=[A-Z])", name) if p]
    head = _singular(raw[-1]) if raw else ""
    return head if len(head) >= 3 and head not in _GENERIC_PARTS else None


def scope(
    texts: Iterable[str],
    snapshot: DatasetSnapshot,
    *,
    protected: Iterable[str] = (),
    backed_steps: Iterable[Any] = (),
) -> Scope:
    names = [n for n, _, _ in snapshot.columns]
    texts = [t or "" for t in texts]
    out = Scope(protected=set(protected), text=" | ".join(texts))
    for text in texts:
        for sentence in sentences(text or ""):
            named = _named(sentence, names)
            bare = sentence  # operation words must not come from the column names themselves
            for name in sorted(named, key=len, reverse=True):
                bare = re.sub(re.escape(name).replace("_", "[_ ]"), " ", bare, flags=re.I)
            if _DEDUPE_WORDS.search(bare):
                out.dedupe = True
            if not named:
                continue
            if _ROW_WORDS.search(bare):
                out.rows |= named
            if _CAST_WORDS.search(bare):
                out.casts |= named
            if _FILL_WORDS.search(bare):
                out.fills |= named
    for step in backed_steps:
        for col in _columns(step):
            out.backed.add((step.op, col))
    return out


def _columns(step: Any) -> list[str]:
    p = step.params
    if step.op == "cast_types":
        return list(p.casts)
    if step.op == "filter_rows":
        return [c.column for c in p.conditions]
    if step.op in {"validate_range", "validate_allowed_values"}:
        return [p.column]
    if step.op == "remove_duplicates":
        return list(p.subset or [])
    return list(getattr(p, "columns", None) or [])


def _stated_values(step: Any, column: str, allowed: Scope) -> bool:
    """A filter or allowed-values check whose literal values the text states ("EU orders (DE,
    FR, IT)") is supported even when the column itself is not named."""
    if step.op == "filter_rows":
        values = [
            v
            for c in step.params.conditions
            if c.column == column
            for v in (c.value if isinstance(c.value, list) else [c.value])
        ]
    elif step.op == "validate_allowed_values":
        values = list(step.params.values)
    else:
        return False
    texts = [str(v) for v in values if v is not None and str(v).strip()]
    return bool(texts) and all(
        re.search(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", allowed.text, re.I)
        for t in texts
    )


def _replace(step: Any, **params: Any) -> Any:
    doc = step.params.model_dump(mode="json")
    doc.update(params)
    return STEP.validate_python({"id": step.id, "op": step.op, "params": doc})


def withhold(
    steps: list[Any], snapshot: DatasetSnapshot, allowed: Scope
) -> tuple[list[Any], list[Finding]]:
    """Remove unsupported consequential parts of model steps; report each as a warning."""
    findings: list[Finding] = []
    types = {n: t for n, t, _ in snapshot.columns}

    def note(step: Any, what: str) -> None:
        findings.append(
            Finding(
                severity="warning",
                code="unrequested_step_withheld",
                path=f"steps.{step.id}",
                message=f"Not applied: {what} (step '{step.id}'). No requirement, policy or "
                "accepted decision asks for it; request it explicitly if you want it.",
            )
        )

    def ok(op: str, col: str, family: set[str]) -> bool:
        # A name not in the source schema (a renamed column, or a mistake that structural
        # validation reports to the model) is not judged here.
        return col not in types or col in family or (op, col) in allowed.backed

    kept: list[Any] = []
    for step in steps:
        if step.id in allowed.protected:
            kept.append(step)
            continue
        if step.op in _ROW_OPS:
            cols = _columns(step)
            loose = [
                c
                for c in cols
                if not ok(step.op, c, allowed.rows) and not _stated_values(step, c, allowed)
            ]
            if loose and step.op == "validate_not_null" and len(loose) < len(cols):
                note(step, f"rejecting rows with a missing {', '.join(loose)}")
                kept.append(_replace(step, columns=[c for c in cols if c not in loose]))
                continue
            if loose:
                note(step, f"{step.op} on {', '.join(loose)}, which can reject or remove rows")
                continue
        elif step.op == "remove_duplicates" and not (
            allowed.dedupe or any(op == "remove_duplicates" for op, _ in allowed.backed)
        ):
            note(step, "removing duplicate rows")
            continue
        elif step.op == "handle_missing":
            cols = list(step.params.columns)
            family = allowed.rows if step.params.strategy == "drop_row" else allowed.fills
            loose = [c for c in cols if not ok(step.op, c, family)]
            what = (
                "removing rows with missing"
                if step.params.strategy == "drop_row"
                else f"filling missing values ({step.params.strategy}) in"
            )
            if loose:
                note(step, f"{what} {', '.join(loose)}")
                rest = [c for c in cols if c not in loose]
                if rest:
                    kept.append(_replace(step, columns=rest))
                continue
        kept.append(step)

    # Type conversions last: a string column that a kept step compares or validates needs its
    # conversion; any other conversion nobody asked for is withheld (values, precision and
    # nullability can change).
    out: list[Any] = []
    for index, step in enumerate(kept):
        if step.op != "cast_types" or step.id in allowed.protected:
            out.append(step)
            continue
        later = json.dumps([s.params.model_dump(mode="json") for s in kept[index + 1 :]])
        casts: dict[str, str] = {}
        loose = []
        for col, target in step.params.casts.items():
            needed = types.get(col) == "string" and f'"{col}"' in later
            if ok("cast_types", col, allowed.casts) or needed:
                casts[col] = target
            else:
                loose.append(f"{col} {types.get(col, '?')} → {target}")
        if loose:
            note(step, f"converting {', '.join(loose)}")
        if casts:
            out.append(_replace(step, casts=casts) if loose else step)
    return out, findings
