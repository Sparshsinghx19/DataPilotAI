"""Confirmed decisions and the accepted-decision coverage check (Milestone 4.1).

A *decision* is something the user settled: an accepted, modified or rejected recommendation,
or an explicit instruction such as "remove the Region_and_Sales_Rep column". Decisions are
applied by code, then verified against the final spec:

* ``explicit_columns``  narrow parser for explicit drop/keep instructions (no NLU beyond that);
* ``enforce``           deterministic correction of model steps where unambiguous (append or
                        narrow the final ``select_columns``, restore a retained column, remove a
                        rejected operation);
* ``verify``            the coverage check: every accepted step is present with the same
                        parameters and relative order, dropped columns are gone, retained columns
                        survive, rejected operations are absent. Violations are ``error`` findings
                        (the planner then corrects with the model, or the plan is invalid).

This is not intent verification of free text and not policy compliance (M5).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter

from app.pipelines.spec import PipelineSpec, Step
from app.pipelines.validation import DatasetSnapshot, Finding, _apply, _Flow

STEP: TypeAdapter[Any] = TypeAdapter(Step)

# Operation order for code-built steps: hygiene, types, missing values, rows, constraints.
_ORDER = {
    "trim_whitespace": 0,
    "cast_types": 1,
    "handle_missing": 2,
    "remove_duplicates": 3,
}


def order_key(step: dict[str, Any]) -> int:
    return _ORDER.get(str(step.get("op")), 4)


@dataclass
class Directives:
    """Column/operation constraints the final spec must satisfy."""

    drops: list[str] = field(default_factory=list)
    retained: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (op, column)
    accepted_steps: list[dict[str, Any]] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.drops or self.retained or self.rejected or self.accepted_steps)

    def merge(self, other: Directives) -> Directives:
        drops = [c for c in dict.fromkeys([*self.drops, *other.drops]) if c not in other.retained]
        retained = [
            c for c in dict.fromkeys([*self.retained, *other.retained]) if c not in other.drops
        ]
        return Directives(
            drops=drops,
            retained=retained,
            rejected=list(dict.fromkeys([*self.rejected, *other.rejected])),
            accepted_steps=[*self.accepted_steps, *other.accepted_steps],
            records=[*self.records, *other.records],
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "drops": self.drops,
            "retained": self.retained,
            "rejected": [list(r) for r in self.rejected],
            "accepted_steps": [s.get("id") for s in self.accepted_steps],
        }


# --------------------------------------------------------------------------------------------
# Explicit instructions
# --------------------------------------------------------------------------------------------

_DROP = re.compile(
    r"\b(?:remove|drop|delete|exclude|discard|omit|eliminate|get\s+rid\s+of|leave\s+out)\b", re.I
)
_KEEP = re.compile(r"\b(?:keep|retain|preserve|restore|add\s+back|bring\s+back|include)\b", re.I)
_EXCEPT = re.compile(r"\b(?:except(?:\s+for)?|excluding|other\s+than|but\s+not)\b", re.I)
_ROW_WORDS = re.compile(
    r"\b(?:rows?|records?|entries|duplicates?|nulls?|missing|blanks?|empty|whitespace|spaces|"
    r"values?|outliers?|negatives?|negative|invalid|where|when|if|with|that|which)\b",
    re.I,
)
_CLAUSE_END = re.compile(
    r"[.;!?\n]|\b(?:then|and\s+(?:then\s+)?(?:keep|retain|validate|filter|"
    r"cast|trim|load|write|save|rename|fill|reject))\b",
    re.I,
)


def _mentions(window: str, names: Sequence[str]) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    lowered = window.lower()
    taken: list[tuple[int, int]] = []
    for name in sorted(names, key=len, reverse=True):
        for m in re.finditer(
            rf"(?<![A-Za-z0-9_]){re.escape(name.lower())}(?![A-Za-z0-9_])", lowered
        ):
            if any(a <= m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            hits.append((m.start(), name))
    return sorted(hits)


def _scan(text: str, verb: re.Pattern[str], names: Sequence[str]) -> list[str]:
    found: list[str] = []
    for match in verb.finditer(text):
        rest = text[match.end() : match.end() + 300]
        end = _CLAUSE_END.search(rest)
        window = rest[: end.start()] if end else rest
        hits = _mentions(window, names)
        if not hits:
            continue
        lead = window[: hits[0][0]]
        if _ROW_WORDS.search(lead):
            continue  # "drop rows where X is null", "remove whitespace from X"
        if verb is _KEEP and (re.search(r"\bonly\b", lead, re.I) or _EXCEPT.search(lead)):
            continue  # "keep only A, B" is a selection, handled by the model/clarification
        found.extend(n for _, n in hits if n not in found)
    return found


def explicit_columns(text: str | None, snapshot: DatasetSnapshot) -> tuple[list[str], list[str]]:
    """(columns the text explicitly drops, columns it explicitly keeps/restores)."""
    if not text:
        return [], []
    names = [n for n, _, _ in snapshot.columns]
    drops = _scan(text, _DROP, names)
    if re.search(r"\bcolumns?\b|\bfields?\b", text, re.I):
        drops += [c for c in _scan(text, _EXCEPT, names) if c not in drops]
    keeps = _scan(text, _KEEP, names)
    return drops, keeps


def strip_explicit(text: str, snapshot: DatasetSnapshot) -> str:
    """Requirement text without the explicit drop phrases (for residual-intent detection)."""
    names = [n for n, _, _ in snapshot.columns]
    out = text
    for name in sorted(names, key=len, reverse=True):
        out = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", " ", out, flags=re.I)
    out = _DROP.sub(" ", out)
    return out


# --------------------------------------------------------------------------------------------
# Enforcement and verification
# --------------------------------------------------------------------------------------------


def _states(snapshot: DatasetSnapshot, steps: Sequence[Any]) -> list[list[str]]:
    flow = _Flow(snapshot)
    states = [list(flow.columns)]
    for i, step in enumerate(steps):
        flow.step_id = step.id
        _apply(flow, step, f"steps[{i}].params")
        states.append(list(flow.columns))
    return states


def _renamed(name: str, steps: Sequence[Any]) -> str:
    for step in steps:
        if step.op == "rename_columns":
            name = step.params.mapping.get(name, name)
    return name


def _key(step: Any) -> tuple[str, str]:
    params = step.params.model_dump(mode="json") if hasattr(step, "params") else step["params"]
    op = step.op if hasattr(step, "op") else step["op"]
    return op, json.dumps(params, sort_keys=True)


def _touches(step: Any, column: str) -> bool:
    p = step.params
    if step.op in {"trim_whitespace", "handle_missing", "validate_not_null"}:
        return column in p.columns
    if step.op == "cast_types":
        return column in p.casts
    if step.op in {"validate_range", "validate_allowed_values"}:
        return bool(p.column == column)
    if step.op == "remove_duplicates":
        return p.subset is None or column in p.subset
    return False


def _without(step: Any, column: str) -> Any | None:
    """``step`` with ``column`` removed from its targets, or None when nothing is left."""
    p = step.params.model_dump(mode="json")
    if step.op in {"trim_whitespace", "handle_missing", "validate_not_null"}:
        p["columns"] = [c for c in p["columns"] if c != column]
        return (
            STEP.validate_python({"id": step.id, "op": step.op, "params": p})
            if p["columns"]
            else None
        )
    if step.op == "cast_types":
        p["casts"] = {k: v for k, v in p["casts"].items() if k != column}
        return (
            STEP.validate_python({"id": step.id, "op": step.op, "params": p})
            if p["casts"]
            else None
        )
    return None


def _unique_id(base: str, steps: Iterable[Any]) -> str:
    used = {s.id for s in steps}
    candidate, n = base, 2
    while candidate in used:
        candidate = f"{base[:58]}_{n}"
        n += 1
    return candidate


def enforce(
    steps: list[Any],
    snapshot: DatasetSnapshot,
    directives: Directives,
    *,
    protected: set[str] | None = None,
) -> tuple[list[Any], list[Finding]]:
    """Apply drops, retained columns and rejected operations to the step list where the
    correction is unambiguous. ``protected`` step ids (code-built accepted steps) are never
    altered by rejections."""
    findings: list[Finding] = []
    protected = protected or set()
    if directives.empty():
        return steps, findings
    # 1. Rejected operations must not appear (unless the user accepted that exact step).
    out: list[Any] = []
    for step in steps:
        current: Any | None = step
        for op, column in directives.rejected:
            if current is None or current.id in protected or current.op != op:
                continue
            if not _touches(current, column):
                continue
            current = _without(current, column) if op != "remove_duplicates" else None
            findings.append(
                Finding(
                    severity="warning",
                    code="rejected_recommendation_removed",
                    path=f"steps.{step.id}",
                    message=f"You rejected '{op}' on {column}; it was removed from step "
                    f"'{step.id}'.",
                )
            )
        if current is not None:
            out.append(current)
    steps = out
    # 2. Accepted drops: absent from the output.
    states = _states(snapshot, steps)
    final = states[-1]
    gone = [_renamed(c, steps) for c in directives.drops]
    present = [c for c in gone if c in final]
    if present:
        keep = [c for c in final if c not in set(gone)]
        if steps and steps[-1].op == "select_columns":
            last = steps[-1]
            steps = [
                *steps[:-1],
                last.model_copy(
                    update={"params": last.params.model_copy(update={"columns": keep})}
                ),
            ]
        else:
            steps = [
                *steps,
                STEP.validate_python(
                    {
                        "id": _unique_id("decided_drop_columns", steps),
                        "op": "select_columns",
                        "params": {"columns": keep},
                    }
                ),
            ]
        findings.append(
            Finding(
                severity="warning",
                code="decision_enforced",
                path="steps",
                message=f"Removed {', '.join(present)} as you decided; the plan as generated kept "
                "it. Column order is unchanged.",
            )
        )
    # 3. Retained columns: restore them into a final selection that dropped them.
    if directives.retained and steps and steps[-1].op == "select_columns":
        states = _states(snapshot, steps)
        before, after = states[-2], states[-1]
        missing = [
            c
            for c in (_renamed(r, steps) for r in directives.retained)
            if c in before and c not in after
        ]
        if missing:
            keep = [c for c in before if c in set(after) | set(missing)]
            last = steps[-1]
            steps = [
                *steps[:-1],
                last.model_copy(
                    update={"params": last.params.model_copy(update={"columns": keep})}
                ),
            ]
            findings.append(
                Finding(
                    severity="warning",
                    code="rejected_recommendation_restored",
                    path=f"steps.{last.id}",
                    message=f"Kept {', '.join(missing)}: you chose to retain it, but the plan as "
                    "generated dropped it.",
                )
            )
    return steps, findings


def verify(spec: PipelineSpec, snapshot: DatasetSnapshot, directives: Directives) -> list[Finding]:
    """The coverage check: accepted decisions represented, rejected ones absent."""
    findings: list[Finding] = []
    steps = list(spec.steps)
    keys = [_key(s) for s in steps]
    last_index = -1
    for accepted in directives.accepted_steps:
        key = (str(accepted["op"]), json.dumps(accepted["params"], sort_keys=True))
        positions = [i for i, k in enumerate(keys) if k == key]
        if not positions:
            findings.append(
                Finding(
                    severity="error",
                    code="decision_not_represented",
                    path="steps",
                    message=f"Accepted decision '{accepted.get('id')}' ({accepted['op']}) is "
                    "missing "
                    "from the plan. Include it exactly as decided.",
                )
            )
            continue
        after = [i for i in positions if i > last_index]
        if not after:
            findings.append(
                Finding(
                    severity="error",
                    code="decision_order_changed",
                    path="steps",
                    message=f"Accepted decision '{accepted.get('id')}' runs out of the decided "
                    "order.",
                )
            )
            continue
        last_index = after[0]
    final = set(_states(snapshot, steps)[-1])
    for column in directives.drops:
        if _renamed(column, steps) in final:
            findings.append(
                Finding(
                    severity="error",
                    code="decision_not_represented",
                    path="steps",
                    message=f"You decided to remove {column}, but the output still contains it. "
                    "End the plan with select_columns without it.",
                )
            )
    for column in directives.retained:
        if _renamed(column, steps) not in final:
            findings.append(
                Finding(
                    severity="error",
                    code="rejected_decision_applied",
                    path="steps",
                    message=f"You chose to keep {column}, but the plan removes it. Keep it in the "
                    "output.",
                )
            )
    accepted_keys = {
        (str(s["op"]), json.dumps(s["params"], sort_keys=True)) for s in directives.accepted_steps
    }
    for op, column in directives.rejected:
        for step in steps:
            if step.op == op and _touches(step, column) and _key(step) not in accepted_keys:
                findings.append(
                    Finding(
                        severity="error",
                        code="rejected_decision_applied",
                        path=f"steps.{step.id}",
                        message=f"You rejected '{op}' on {column}; remove it from step "
                        f"'{step.id}'.",
                    )
                )
    return findings
