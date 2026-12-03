"""Clarification-first planning (Milestone 3.1).

Materially ambiguous requirements are detected **deterministically** from the requirement and the
schema, before any model call, and answered through structured, schema-aware questions with
suggested answers and a free-text field. Answers are then resolved by code into explicit steps
(column selection, generic hygiene) so the model never guesses which columns are "relevant" and
never invents business rules the user did not choose. When the answers fully determine the plan
and no policy sources apply, no inference is needed at all.

Detection is intentionally narrow (column-subset requests without named columns, and "clean"
without any concrete operation); everything else is left to the model, which may still return
``clarification_required`` with free-text questions.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.intelligence.decisions import Directives, order_key, strip_explicit
from app.intelligence.models import Effect, Recommendation
from app.pipelines.spec import NUMERIC_TYPES, SUPPORTED_OPS
from app.pipelines.validation import DatasetSnapshot

QuestionId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,40}$")]


class ClarificationOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Annotated[str, StringConstraints(max_length=128)]
    label: Annotated[str, StringConstraints(max_length=200)]
    description: Annotated[str, StringConstraints(max_length=400)] | None = None
    # Recommendation options: what choosing it does, built by code and stored server-side with
    # the question (an answer only names the option, it cannot supply steps).
    effect: Effect | None = None


class ClarificationQuestion(BaseModel):
    """``multi``/``single``: choose from ``options`` (``suggested`` preselected); ``text``: free
    answer. ``allow_custom`` adds a free-text field to any kind."""

    model_config = ConfigDict(extra="forbid")

    id: QuestionId
    question: Annotated[str, StringConstraints(max_length=500)]
    kind: Literal["multi", "single", "text"] = "text"
    options: Annotated[list[ClarificationOption], Field(max_length=500)] = []
    suggested: Annotated[list[str], Field(max_length=500)] = []
    allow_custom: bool = True
    reason: Annotated[str, StringConstraints(max_length=600)] | None = None
    source: Literal["planner", "model", "intelligence"] = "planner"
    # M4.1: evidence-backed recommendation behind an ``intelligence`` question, and the schema
    # fingerprint it was computed for (answers against a changed schema are refused as stale).
    recommendation: Recommendation | None = None
    fingerprint: str | None = None


class ClarificationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: QuestionId
    values: Annotated[
        list[Annotated[str, StringConstraints(max_length=128)]], Field(max_length=500)
    ] = []
    custom: Annotated[str, StringConstraints(max_length=1000)] | None = None

    @field_validator("custom")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value or None


def as_questions(raw: list[Any] | None) -> list[ClarificationQuestion]:
    """Stored questions (structured dicts, or plain strings from earlier versions)."""
    questions: list[ClarificationQuestion] = []
    for i, item in enumerate(raw or [], start=1):
        if isinstance(item, str):
            questions.append(ClarificationQuestion(id=f"q{i}", question=item[:500], source="model"))
        elif isinstance(item, dict):
            questions.append(ClarificationQuestion.model_validate(item))
    return questions


# --------------------------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------------------------

_SUBSET = re.compile(
    r"\b(?:relevant|important|useful|necessary|needed|required|key|main|meaningful|essential|"
    r"pertinent)\s+(?:columns?|fields?|attributes?|features?)\b"
    r"|\b(?:unnecessary|irrelevant|useless|unneeded|extra|redundant)\s+(?:columns?|fields?)\b"
    r"|\b(?:columns?|fields?)\s+(?:that|which)\s+(?:matter|are\s+(?:relevant|needed|useful))\b"
    r"|\b(?:only|just)\s+(?:the\s+)?(?:columns?|fields?)\s+(?:i|we)\s+need\b",
    re.I,
)
_CLEAN = re.compile(r"\bclean(?:s|ed|ing|se|up)?\b|\btidy\b|\bsanitize\b", re.I)
_CONCRETE = re.compile(
    r"\b(?:dedup\w*|duplicates?|missing|nulls?|blank|empty|trim|whitespace|cast|convert|"
    r"types?|negative|range|between|filter|remove\s+rows|drop\s+rows|valid\w*|format|rename|"
    r"fill|unique|allowed|reject|positive|greater|less|equal)\b",
    re.I,
)
# Requests that leave the concrete improvements to the system ("improve data types where
# appropriate", "identify redundant information"): evidence-backed recommendations answer them,
# even when the same requirement also contains explicit operations or policies.
_BROAD = re.compile(
    r"\b(?:improv\w*|optimi[sz]\w*|enhanc\w*|redundan\w*|where\s+(?:appropriate|needed|"
    r"necessary|possible)|as\s+(?:appropriate|needed|necessary)|best\s+practices?|"
    r"recommend\w*|suggest\w*|appropriate\s+(?:data\s+)?types?|proper\s+(?:data\s+)?types?)\b",
    re.I,
)


def broad_improvement(requirement: str) -> bool:
    return bool(_BROAD.search(requirement))


# Constraint kinds (M5 extraction) and the step operation that implements them.
KIND_OPS = {
    "cast": "cast_types",
    "fill_missing": "handle_missing",
    "not_null": "validate_not_null",
    "range": "validate_range",
    "allowed_values": "validate_allowed_values",
    "unique": "validate_unique",
    "dedupe": "remove_duplicates",
    "filter": "filter_rows",
    "trim": "trim_whitespace",
    "drop_column": "select_columns",
    "keep_column": "select_columns",
    "prohibited_column": "select_columns",
}


def stated_operations(
    texts: list[tuple[str, bool]], snapshot: DatasetSnapshot
) -> set[tuple[str, str]]:
    """(op, column) pairs that the requirement or a policy statement already decides. A
    recommendation for one of them is not asked: an explicit instruction needs no confirmation,
    and a mandatory policy rule must not be offered as optional (rejecting it would not make
    the plan compliant)."""
    from app.validation.extract import extract  # local: validation imports pipelines modules

    columns = [(n, t) for n, t, _ in snapshot.columns]
    found: set[tuple[str, str]] = set()
    for text, policy in texts:
        source = "policy" if policy else "requirement"
        for c in extract(text, columns, source=source, policy=policy):  # type: ignore[arg-type]
            op = KIND_OPS.get(c.kind)
            if op is None or (policy and c.modality not in {"mandatory", "exception"}):
                continue
            for col in c.columns:
                found.add((op, col))
    return found


_BAD_VALUES = re.compile(
    r"\b(?:bad|invalid|wrong|incorrect|weird|dirty|messy|broken|garbage|suspicious|odd)\s+"
    r"(?:values?|data|rows|records|entries|numbers)\b",
    re.I,
)
_IDENTIFIER = re.compile(r"`([^`]{2,64})`|\b([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)\b")
_NOT_A_COLUMN = re.compile(
    r"\s+(?:steps?|operations?|ops?|functions?|calls?|commands?|tools?|scripts?)\b"
)
_NEW_NAME = re.compile(r"\b(?:to|as|into|named|called|table|dataset|destination)\s+[`'\"]?$")
_DATE_NAME = re.compile(r"(date|time|_at$|_on$|timestamp|day)", re.I)
_FILLER = re.compile(
    r"\b(?:the|a|an|this|that|my|our|data|dataset|table|file|please|i|we|want|need|would|"
    r"like|to|and|only|just|keep|it|so|with|of|for|me|can|you|make|also|then|all|some)\b",
    re.I,
)


def _mentions_columns(requirement: str, snapshot: DatasetSnapshot) -> bool:
    text = requirement.lower()
    return any(name.lower() in text for name, _, _ in snapshot.columns if len(name) > 2)


def redundant_columns(snapshot: DatasetSnapshot) -> dict[str, str]:
    """Columns that look derived from others, e.g. ``Region_and_Sales_Rep`` when ``Region`` and
    ``Sales_Rep`` exist. A suggestion only; the user decides."""
    names = {n.lower(): n for n, _, _ in snapshot.columns}
    found: dict[str, str] = {}
    for name, _, _ in snapshot.columns:
        parts = re.split(r"_and_|_&_| and ", name, flags=re.I)
        if len(parts) == 2 and all(p.lower() in names for p in parts):
            found[name] = f"combines {names[parts[0].lower()]} and {names[parts[1].lower()]}"
    return found


def _string_columns(snapshot: DatasetSnapshot) -> list[str]:
    return [n for n, t, _ in snapshot.columns if t == "string"]


def _numeric_columns(snapshot: DatasetSnapshot) -> list[str]:
    return [n for n, t, _ in snapshot.columns if t in NUMERIC_TYPES]


def _date_like_text(snapshot: DatasetSnapshot) -> list[str]:
    return [n for n, t, _ in snapshot.columns if t == "string" and _DATE_NAME.search(n)]


def _short(names: list[str], limit: int = 6) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def unknown_identifiers(requirement: str, snapshot: DatasetSnapshot) -> list[str]:
    """Column-like names in the requirement (snake_case or `backticked`) that the schema lacks."""
    known = {n.lower() for n, _, _ in snapshot.columns}
    found: list[str] = []
    for match in _IDENTIFIER.finditer(requirement):
        token = (match.group(1) or match.group(2)).strip()
        before = requirement[max(0, match.start() - 24) : match.start()].lower()
        after = requirement[match.end() : match.end() + 16].lower()
        if _NEW_NAME.search(before):
            continue  # an output name ("rename X to new_name", "into table sales_clean")
        if _NOT_A_COLUMN.match(after) or token.lower() in SUPPORTED_OPS:
            continue  # an operation/function name ("a run_python step"), not a column
        if token.lower() not in known and token not in found:
            found.append(token)
    return found[:3]


def _target_columns(requirement: str, snapshot: DatasetSnapshot) -> list[str]:
    """Columns the requirement refers to by word ("price columns" -> Unit_Price), else []."""
    words = {w.lower().rstrip("s") for w in re.findall(r"[A-Za-z]{3,}", requirement)}
    words -= {"column", "value", "data", "bad", "row", "the", "fix", "clean", "invalid"}
    hits = []
    for name, _, _ in snapshot.columns:
        parts = {p.lower().rstrip("s") for p in re.split(r"[_\s]+|(?<=[a-z])(?=[A-Z])", name)}
        if parts & words:
            hits.append(name)
    return hits


def detect(requirement: str, snapshot: DatasetSnapshot) -> list[ClarificationQuestion]:
    """Schema-aware questions for materially ambiguous requirements (no model call)."""
    questions: list[ClarificationQuestion] = []
    for token in unknown_identifiers(requirement, snapshot):
        close = difflib.get_close_matches(
            token.lower(), [n.lower() for n, _, _ in snapshot.columns], n=4, cutoff=0.4
        )
        by_lower = {n.lower(): n for n, _, _ in snapshot.columns}
        slug = re.sub(r"[^a-z0-9_]", "_", token.lower())[:30]
        questions.append(
            ClarificationQuestion(
                id=f"column_{slug}",
                question=f"“{token}” is not a column of {snapshot.name}. Which column did you "
                "mean? (Computed columns are not supported.)",
                kind="single",
                options=[ClarificationOption(value=by_lower[c], label=by_lower[c]) for c in close],
                suggested=[],
                reason="The planner never invents columns.",
            )
        )
    if _BAD_VALUES.search(requirement) and not _CONCRETE.search(requirement):
        targets = _target_columns(requirement, snapshot) or _numeric_columns(snapshot)
        numeric_targets = [c for c in targets if c in set(_numeric_columns(snapshot))]
        options = [
            ClarificationOption(
                value="missing", label="Missing values", description=f"In {_short(targets)}"
            )
        ]
        if numeric_targets:
            options.append(
                ClarificationOption(
                    value="negative",
                    label="Negative numbers",
                    description=f"In {_short(numeric_targets)}",
                )
            )
        questions.append(
            ClarificationQuestion(
                id="bad_values",
                question=f"What makes a value “bad” in {_short(targets)}? Rows with such "
                "values will be rejected.",
                kind="multi",
                options=options,
                suggested=[],
                reason="“Bad values” is not defined by the schema; describe other rules (for "
                "example an allowed range) in the text field.",
            )
        )
    if _SUBSET.search(requirement) and not _mentions_columns(requirement, snapshot):
        redundant = redundant_columns(snapshot)
        options = [
            ClarificationOption(
                value=name,
                label=name,
                description=f"{type_}{', nullable' if nullable else ''}"
                + (f"; looks redundant ({redundant[name]})" if name in redundant else ""),
            )
            for name, type_, nullable in snapshot.columns
        ]
        questions.append(
            ClarificationQuestion(
                id="keep_columns",
                question=f"Which of the {len(snapshot.columns)} columns of {snapshot.name} "
                "should the output keep?",
                kind="multi",
                options=options,
                suggested=[n for n, _, _ in snapshot.columns],
                reason="“Relevant columns” is not defined by the data; the planner will not "
                "drop columns without your choice. Nothing is preselected for removal"
                + (
                    f"; {_short(sorted(redundant))} look(s) redundant (see the recommendations)."
                    if redundant
                    else "."
                ),
            )
        )
    if _CLEAN.search(requirement) and not _CONCRETE.search(requirement):
        options = [
            ClarificationOption(
                value="dedupe_rows",
                label="Remove exact duplicate rows",
                description="Rows identical in every column are kept once.",
            )
        ]
        strings = _string_columns(snapshot)
        if strings:
            options.append(
                ClarificationOption(
                    value="trim_text",
                    label=f"Trim leading/trailing whitespace in text columns ({len(strings)})",
                    description=_short(strings),
                )
            )
        nullable = [n for n, _, nl in snapshot.columns if nl]
        if nullable:
            options.append(
                ClarificationOption(
                    value="drop_missing",
                    label="Drop rows with missing values",
                    description=f"In nullable kept columns: {_short(nullable)}",
                )
            )
        dates = _date_like_text(snapshot)
        if dates:
            options.append(
                ClarificationOption(
                    value="cast_dates",
                    label="Convert date-like text columns to dates (reject unparseable rows)",
                    description=_short(dates),
                )
            )
        numeric = _numeric_columns(snapshot)
        if numeric:
            options.append(
                ClarificationOption(
                    value="non_negative",
                    label="Reject rows with negative numeric values",
                    description=f"Business rule; applies to {_short(numeric)}",
                )
            )
        questions.append(
            ClarificationQuestion(
                id="cleaning",
                question="Which cleaning steps should the pipeline apply?",
                kind="multi",
                options=options,
                suggested=[o.value for o in options if o.value in {"dedupe_rows", "trim_text"}],
                reason="“Clean” does not say which operations to apply. Generic hygiene is "
                "suggested; business rules (such as rejecting negatives) are only applied if "
                "you choose them.",
            )
        )
    return questions


MAX_RECOMMENDATION_QUESTIONS = 8

# Summary prefixes of recommendation decisions. A decision is enforced structurally (accepted
# steps are protected, drops and rejected operations are directives), so its summary text must
# never be read back as a requirement: "Rejected: Enforce Discount between 0 and 1" is not a
# request to enforce that range, and "Accepted: Remove Region_and_Sales_Rep" does not authorize
# row rejection on Region or Sales_Rep.
DECISION_ACCEPTED = "Accepted: "
DECISION_REJECTED = "Rejected: "


def is_decision_summary(text: str) -> bool:
    return text.startswith((DECISION_ACCEPTED, DECISION_REJECTED))


def recommendation_questions(
    recommendations: list[Recommendation],
    snapshot: DatasetSnapshot,
    existing: list[ClarificationQuestion],
    explicit: set[str],
    stated: set[tuple[str, str]] | None = None,
) -> list[ClarificationQuestion]:
    """Dataset-specific decisions from supported transformation recommendations (M4.1).

    Consequential recommendations (drop, row removal, imputation, type change, constraint) get
    no preselected answer; low-impact ones (trimming) suggest ``accept``. Recommendations about
    columns the user already settled explicitly, or covered by a generic M3.1 question, are not
    asked again. Unanswered recommendation questions are simply not applied."""
    covered: set[str] = set()
    if any(q.id == "cleaning" for q in existing):
        covered |= {"rec_dedupe_rows", "rec_trim_text"}
    questions: list[ClarificationQuestion] = []
    for rec in recommendations:
        if rec.kind != "transformation" or not rec.supported or not rec.options:
            continue
        if rec.id in covered or (set(rec.columns) & explicit):
            continue
        if stated and _decided_by(rec, stated):
            continue
        if len(questions) >= MAX_RECOMMENDATION_QUESTIONS:
            break
        basis = {
            "record_verified": "checked against the records",
            "statistical": "statistical association",
            "metadata": "declared metadata only",
            "name_heuristic": "column names only (unverified)",
        }[rec.basis]
        questions.append(
            ClarificationQuestion(
                id=rec.id[:41],
                question=f"{rec.title}?",
                kind="single",
                options=[
                    ClarificationOption(
                        value=o.value, label=o.label, description=o.description, effect=o.effect
                    )
                    for o in rec.options
                ],
                suggested=[] if rec.requires_approval else ["accept"],
                allow_custom=True,
                reason=f"{rec.discovered} Evidence: {basis}. {rec.why}"[:600],
                source="intelligence",
                recommendation=rec,
                fingerprint=snapshot.fingerprint,
            )
        )
    return questions


def _decided_by(rec: Recommendation, stated: set[tuple[str, str]]) -> bool:
    """Every operation the recommendation would add is already stated explicitly."""
    pairs = {
        (str(step.get("op")), column)
        for option in rec.options
        if option.value == "accept"
        for step in option.effect.steps
        for column in _step_columns(step)
    }
    pairs |= {
        ("select_columns", column)
        for option in rec.options
        if option.value == "accept"
        for column in option.effect.drop_columns
    }
    return bool(pairs) and pairs <= stated


# --------------------------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------------------------


class AnswerError(ValueError):
    """An answer does not match its question (unknown id or option)."""


class StaleRecommendationError(AnswerError):
    """A recommendation was computed for a schema that has since changed."""


@dataclass
class Resolution:
    """Answers turned into deterministic steps and prompt text."""

    pre_steps: list[dict[str, Any]] = field(default_factory=list)
    keep_columns: list[str] | None = None
    notes: list[str] = field(default_factory=list)  # user free text, passed to the model
    summary: list[str] = field(default_factory=list)  # human-readable decisions
    # M4.1 recommendation decisions (accepted drops, retained columns, rejected operations,
    # accepted code-built steps) with provenance records; enforced and verified by the planner.
    directives: Directives = field(default_factory=Directives)

    @property
    def needs_model_for_answers(self) -> bool:
        return bool(self.notes)

    def prompt_block(self) -> str | None:
        if not (self.summary or self.notes):
            return None
        lines = [f"- {s}" for s in self.summary]
        lines += [f"- User note: {n}" for n in self.notes]
        if self.directives.retained:
            lines.append(
                f"- Keep these columns in the output: {', '.join(self.directives.retained)}."
            )
        lines.append(
            "- These steps are applied automatically by the planner: do NOT repeat them and do "
            "NOT add select_columns; column selection is applied as the final step. The user "
            "made these choices; do not restate them as your own assumptions."
        )
        return "\n".join(lines)


def resolve(
    questions: list[ClarificationQuestion],
    answers: list[ClarificationAnswer],
    snapshot: DatasetSnapshot,
    requirement: str = "",
) -> Resolution:
    by_id = {q.id: q for q in questions}
    by_column = {n for n, _, _ in snapshot.columns}
    resolution = Resolution()
    keep: list[str] | None = None
    cleaning: list[str] = []
    bad_values: list[str] = []
    bad_targets: list[str] = []
    for answer in answers:
        question = by_id.get(answer.question_id)
        if question is None:
            raise AnswerError(f"Unknown question '{answer.question_id}'.")
        allowed = {o.value for o in question.options}
        if question.kind in {"multi", "single"}:
            unknown = [v for v in answer.values if v not in allowed]
            if unknown:
                raise AnswerError(f"Unknown option for '{question.id}'.")
            if question.kind == "single" and len(answer.values) > 1:
                raise AnswerError(f"'{question.id}' takes one option.")
        if question.source == "intelligence":
            _resolve_recommendation(question, answer, snapshot, resolution)
            continue
        if answer.custom:
            resolution.notes.append(f"{question.question} {answer.custom}"[:1200])
        if question.kind == "text" and answer.values:
            resolution.notes.append(f"{question.question} {'; '.join(answer.values)}"[:1200])
        if question.id == "keep_columns":
            if not answer.values:
                raise AnswerError("Choose at least one column to keep.")
            order = [n for n, _, _ in snapshot.columns]
            keep = [n for n in order if n in set(answer.values)]
        elif question.id == "cleaning":
            cleaning = list(answer.values)
        elif question.id == "bad_values":
            bad_values = list(answer.values)
            bad_targets = [
                c for c in _target_columns(requirement, snapshot) if c in by_column
            ] or _numeric_columns(snapshot)
        elif question.id.startswith("column_") and answer.values:
            resolution.notes.append(
                f"By “{question.question.split('”')[0].lstrip('“')}” the user means column "
                f"{answer.values[0]}."
            )
    missing = [
        q.id
        for q in questions
        if q.source == "planner" and q.id not in {a.question_id for a in answers}
    ]
    if missing:
        raise AnswerError(f"Answer every question (missing: {', '.join(missing)}).")

    kept = set(keep) if keep is not None else {n for n, _, _ in snapshot.columns}
    types = {n: t for n, t, _ in snapshot.columns}
    if "trim_text" in cleaning:
        cols = [n for n in _string_columns(snapshot) if n in kept]
        if cols:
            resolution.pre_steps.append(
                {"id": "clarified_trim_text", "op": "trim_whitespace", "params": {"columns": cols}}
            )
            resolution.summary.append(f"Trim whitespace in {_short(cols)}.")
    if "cast_dates" in cleaning:
        cols = [n for n in _date_like_text(snapshot) if n in kept]
        if cols:
            resolution.pre_steps.append(
                {
                    "id": "clarified_cast_dates",
                    "op": "cast_types",
                    "params": {"casts": dict.fromkeys(cols, "date"), "on_error": "reject_row"},
                }
            )
            resolution.summary.append(f"Cast {_short(cols)} to date (reject unparseable rows).")
    if "drop_missing" in cleaning:
        cols = [n for n, _, nl in snapshot.columns if nl and n in kept]
        if cols:
            resolution.pre_steps.append(
                {
                    "id": "clarified_drop_missing",
                    "op": "handle_missing",
                    "params": {"columns": cols, "strategy": "drop_row"},
                }
            )
            resolution.summary.append(f"Drop rows with missing values in {_short(cols)}.")
    if "dedupe_rows" in cleaning:
        resolution.pre_steps.append(
            {"id": "clarified_dedupe_rows", "op": "remove_duplicates", "params": {"subset": None}}
        )
        resolution.summary.append("Remove exact duplicate rows.")
    if "non_negative" in cleaning:
        for name in [n for n in _numeric_columns(snapshot) if n in kept]:
            slug = re.sub(r"[^a-z0-9_]", "_", name.lower())[:40]
            resolution.pre_steps.append(
                {
                    "id": f"clarified_non_negative_{slug}",
                    "op": "validate_range",
                    "params": {"column": name, "min": 0, "on_failure": "reject_row"},
                }
            )
        resolution.summary.append(
            "Reject rows with negative values in "
            f"{_short([n for n in kept if types[n] in NUMERIC_TYPES])}."
        )
    if "missing" in bad_values and bad_targets:
        resolution.pre_steps.append(
            {
                "id": "clarified_bad_missing",
                "op": "validate_not_null",
                "params": {"columns": bad_targets, "on_failure": "reject_row"},
            }
        )
        resolution.summary.append(f"Reject rows with missing values in {_short(bad_targets)}.")
    if "negative" in bad_values:
        numeric = [c for c in bad_targets if types.get(c) in NUMERIC_TYPES]
        for name in numeric:
            slug = re.sub(r"[^a-z0-9_]", "_", name.lower())[:40]
            resolution.pre_steps.append(
                {
                    "id": f"clarified_bad_negative_{slug}",
                    "op": "validate_range",
                    "params": {"column": name, "min": 0, "on_failure": "reject_row"},
                }
            )
        if numeric:
            resolution.summary.append(f"Reject rows with negative values in {_short(numeric)}.")
    directives = resolution.directives
    if keep is not None:
        conflict = [c for c in directives.retained if c not in kept]
        if conflict:
            raise AnswerError(
                f"You chose to keep {_short(conflict)} in a recommendation but unselected it in "
                "the column list. Make the two answers agree."
            )
        keep = [c for c in keep if c not in set(directives.drops)]
        if not keep:
            raise AnswerError("The decisions remove every column; keep at least one.")
        resolution.keep_columns = keep
        dropped = [n for n, _, _ in snapshot.columns if n not in set(keep)]
        resolution.summary.append(
            f"Keep {len(keep)} column(s)" + (f"; drop {_short(dropped)}." if dropped else ".")
        )
    elif len(directives.drops) >= len(snapshot.columns):
        raise AnswerError("The decisions remove every column; keep at least one.")
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for step in resolution.pre_steps:
        key = json.dumps([step["op"], step["params"]], sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(step)
    resolution.pre_steps = sorted(unique, key=order_key)
    return resolution


def _resolve_recommendation(
    question: ClarificationQuestion,
    answer: ClarificationAnswer,
    snapshot: DatasetSnapshot,
    resolution: Resolution,
) -> None:
    rec = question.recommendation
    if rec is None:  # pragma: no cover - intelligence questions always carry one
        return
    if question.fingerprint and question.fingerprint != snapshot.fingerprint:
        raise StaleRecommendationError(
            f"The recommendation '{rec.title}' was made for an earlier schema. Plan again to get "
            "current recommendations."
        )
    options = {o.value: o for o in question.options}
    choice = answer.values[0] if answer.values else None
    directives = resolution.directives
    record: dict[str, Any] = {
        "recommendation_id": rec.id,
        "title": rec.title,
        "finding_ids": rec.finding_ids,
        "basis": rec.basis,
        "requires_approval": rec.requires_approval,
        "option": choice,
        "custom": answer.custom,
        "source": "recommendation",
    }
    if answer.custom:
        resolution.notes.append(f"About \u201c{rec.title}\u201d: {answer.custom}"[:1200])
    if choice is None:
        record["decision"] = "modified" if answer.custom else "undecided"
        directives.records.append(record)
        return
    option = options[choice]
    if choice == "reject":
        record["decision"] = "rejected"
        for other in question.options:
            effect = other.effect or Effect()
            directives.retained.extend(
                c for c in effect.drop_columns if c not in directives.retained
            )
            for step in effect.steps:
                for column in _step_columns(step):
                    if (step["op"], column) not in directives.rejected:
                        directives.rejected.append((step["op"], column))
        resolution.summary.append(f"{DECISION_REJECTED}{rec.title} (kept as is).")
    else:
        record["decision"] = "accepted" if choice == "accept" else "modified"
        effect = option.effect or Effect()
        for column in effect.drop_columns:
            if column not in directives.drops:
                directives.drops.append(column)
        resolution.pre_steps.extend(effect.steps)
        directives.accepted_steps.extend(effect.steps)
        resolution.summary.append(f"{DECISION_ACCEPTED}{option.label} ({rec.title}).")
    record["effect"] = (option.effect or Effect()).model_dump()
    directives.records.append(record)


def _step_columns(step: dict[str, Any]) -> list[str]:
    params = step.get("params", {})
    if step.get("op") == "remove_duplicates":
        return ["*"]
    if isinstance(params.get("columns"), list):
        return [str(c) for c in params["columns"]]
    if "casts" in params:
        return [str(c) for c in params["casts"]]
    if "column" in params:
        return [str(params["column"])]
    return []


def select_step(columns: list[str]) -> dict[str, Any]:
    return {"id": "clarified_keep_columns", "op": "select_columns", "params": {"columns": columns}}


_OBJECTIVE_WORDS = re.compile(
    r"\b(?:prepare|prep|ready|get|set|up|analysis|analyses|analytics|analy[sz]e|analy[sz]ing|"
    r"sales|revenue|reporting|reports?|dashboards?|bi|business|intelligence|forecast\w*|"
    r"machine|learning|ml|model\w*|features?|purposes?|use|downstream|insights?|"
    r"performance|trends?|general|quality|recommendations?|recommended|suggested)\b",
    re.I,
)


def residual_intent(requirement: str, snapshot: DatasetSnapshot | None = None) -> str:
    """What the requirement asks for beyond the patterns clarification covers. Empty means the
    answers fully determine the plan (no inference needed). M4.1: objective phrases ("prepare
    this dataset for sales analysis") and explicit column drops are covered too."""
    text = requirement
    if snapshot is not None:
        text = strip_explicit(text, snapshot)
    text = _SUBSET.sub(" ", text)
    text = _OBJECTIVE_WORDS.sub(" ", text)
    text = _CLEAN.sub(" ", text)
    text = re.sub(r"\b(?:columns?|fields?|rows?)\b", " ", text, flags=re.I)
    text = _FILLER.sub(" ", text)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
