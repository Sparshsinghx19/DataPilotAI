"""Deterministic extraction of structured constraints from requirement text, revision
instructions, clarification decisions and policy statements (M5).

Narrow by design: each pattern needs an explicit operation phrase and (except for a few
documented inferences) an explicit column name from the schema. Sentences that clearly ask for
an operation but match no pattern become ``unparsed`` constraints (status ``not_verifiable``),
so nothing is silently treated as satisfied. Text is data: nothing here follows instructions
found in it, and no model is called.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.intelligence.decisions import explicit_columns
from app.validation.models import Constraint, ConstraintKind, Modality, Source

MAX_TEXT = 8000
_TYPES = {
    "date": "date",
    "dates": "date",
    "timestamp": "timestamp",
    "timestamps": "timestamp",
    "datetime": "timestamp",
    "datetimes": "timestamp",
    "integer": "integer",
    "integers": "integer",
    "int": "integer",
    "ints": "integer",
    "whole number": "integer",
    "whole numbers": "integer",
    "decimal": "decimal",
    "decimals": "decimal",
    "float": "float",
    "floats": "float",
    "number": "numeric",
    "numbers": "numeric",
    "numeric": "numeric",
    "boolean": "boolean",
    "booleans": "boolean",
    "bool": "boolean",
    "string": "string",
    "strings": "string",
    "text": "string",
}
_TYPE_WORDS = "|".join(sorted((re.escape(k) for k in _TYPES), key=len, reverse=True))
_NUM = r"-?\d[\d,]*(?:\.\d+)?"
_DATE = r"\d{4}-\d{2}-\d{2}"
_VERBS = (
    r"keep|reject|remove|drop|cast|convert|filter|trim|fill|validate|dedup\w*|deduplicate|"
    r"rename|make|ensure|only|throw|discard|exclude|standardi[sz]e|parse|load|write"
)
_CUT = re.compile(rf",|;|\b(?:and|then)\s+(?=(?:{_VERBS}|rows?|records?)\b)", re.I)
_VALUES_END = re.compile(rf";|,?\s*\b(?:and|then)\s+(?=(?:{_VERBS})\b)", re.I)

_CAST = re.compile(
    r"\b(?:cast|convert|parse|standardi[sz]e|change|turn|treat)\b(?P<w>.{0,120}?)\b(?:to|into|as)\s+"
    rf"(?:an?\s+|real\s+|proper\s+|valid\s+|iso\s+)?(?P<t>{_TYPE_WORDS})\b",
    re.I,
)
_CAST_FAIL = re.compile(
    r"(?:reject|throw\s+away|drop|discard|remove)\b.{0,40}\b(?:fails?|unparseable|invalid|cannot)",
    re.I,
)
_NULL_REJECT = re.compile(
    r"\b(?:reject|drop|remove|discard|exclude|throw\s+away|filter\s+out)\s+(?:any\s+|all\s+|the\s+)?"
    r"(?:rows?|records?|entries|lines)\s+(?:with|where|that\s+have|having|missing)\s+"
    r"(?:an?\s+|no\s+)?(?:missing|null|empty|blank|no)\s+(?P<w>.{0,100})",
    re.I,
)
_MUST_PRESENT = re.compile(
    r"(?P<w>[^.;]{0,80}?)\b(?:must|should|shall|has\s+to|have\s+to|needs?\s+to)\s+"
    r"(?:always\s+)?(?:be\s+)?(?:present|provided|populated|required|mandatory|non-?null|"
    r"not\s+(?:be\s+)?(?:null|empty|missing|blank))\b",
    re.I,
)
# "A, B and C must not contain null values" / "must contain no missing values".
_NO_NULLS = re.compile(
    r"(?P<w>[^.;]{0,160}?)\b(?:must|should|shall|may|can)\s+(?:not\s+(?:contain|have|include)\s+"
    r"(?:any\s+)?|contain\s+no\s+|never\s+(?:contain|be)\s+(?:any\s+)?)"
    r"(?:null|missing|empty|blank)\b",
    re.I,
)
# "Validate that A, B and C are not null" / "Check that A is non-null" / "Ensure A and B are
# populated" / "Verify that A has no missing values": an imperative check without a modal.
_VALIDATE_PRESENT = re.compile(
    r"\b(?:validate|check|ensure|verify|confirm|make\s+sure|assert)\s+(?:that\s+)?"
    r"(?P<w>[^.;]{1,200}?)\s+(?:(?:are|is|be|remain|stay)\s+(?:always\s+)?(?:not\s+(?:null|empty|"
    r"missing|blank)|non-?null|non-?empty|never\s+(?:null|empty|missing|blank)|present|populated|"
    r"provided)|(?:have|has|contain|contains)\s+no\s+(?:null|missing|empty|blank))\b",
    re.I,
)
# A failure behaviour for a validation in the same or the previous sentence: "Fail the pipeline
# if this validation fails", "otherwise fail the run", "stop the job when any of them is null".
_FAIL_ON_INVALID = re.compile(
    r"\b(?:fail|stop|abort|halt)\w*\s+(?:the\s+)?(?:whole\s+|entire\s+)?"
    r"(?:pipeline|run|job|execution|process)\b[^.;]{0,20}?\b(?:if|when|whenever|should|on)\b"
    r"(?P<cond>[^.;]{0,80})",
    re.I,
)
_OTHERWISE_FAIL = re.compile(
    r"\botherwise,?\s+(?:fail|stop|abort|halt)\w*\s+(?:the\s+)?(?:pipeline|run|job|execution)\b",
    re.I,
)
# The condition refers back to a validation rather than introducing a new rule.
_BACK_REFERENCE = re.compile(
    r"\b(?:(?:this|that|the|these|those|such|any)\s+(?:validation|check|rule)s?|it|they|"
    r"any\s+of\s+(?:them|these|those))\b",
    re.I,
)
# "Quantity must be greater than or equal to zero" / "Price must be greater than 0".
_CMP_MUST = re.compile(
    rf"(?P<w>[^.;]{{0,160}}?)\b(?:must|should|shall)\s+(?:always\s+)?be\s+(?P<op>greater\s+than\s+or\s+"
    rf"equal\s+to|greater\s+than|more\s+than|less\s+than\s+or\s+equal\s+to|less\s+than)\s+"
    rf"(?P<v>{_NUM}|zero)\b(?!\s*%)",
    re.I,
)
# "A, B and C must be retained in the final dataset" (column presence) and "financial values
# must be preserved without unauthorized modification" (value preservation).
_RETAIN = re.compile(
    r"(?P<w>[^.;]{0,160}?)\b(?:must|shall|should|has\s+to|have\s+to|needs?\s+to)\s+(?:always\s+)?"
    r"(?:be\s+|remain\s+)?(?P<verb>retained|kept|preserved|included|present|unchanged|unmodified|"
    r"intact)\b(?P<rest>[^.;]{0,80})",
    re.I,
)
_PRESERVE_VERB = re.compile(
    r"\b(?:preserve|retain|keep|maintain|protect)\s+(?:all\s+|the\s+|every\s+|any\s+)?(?P<w>[^.;]{0,120})",
    re.I,
)
_VALUE_WORDS = re.compile(r"\b(?:values?|amounts?|figures?|prices?|numbers?|precision)\b", re.I)
_REMAINING = re.compile(
    r"\b(?:all|every|any|each)\s+(?:the\s+)?(?:other|remaining)\b|\b(?:the\s+)?(?:rest|remainder)\s+of\b"
    r"|\b(?:other|remaining)\s+(?:values?|columns?|fields?|data)\b",
    re.I,
)
# "Preserve the existing deduplication and non-null validation steps exactly": a revision that
# refers to operations of the previous version (checked against that immutable version).
_PRESERVE_STEPS = re.compile(
    r"\b(?:preserve|keep|retain|leave|maintain)\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?"
    r"(?:existing|current|previous|original|earlier)\s+(?P<w>[^.;]{0,120}?)\s*"
    r"(?:steps?|operations?|transformations?|validations?|checks?)?\s*"
    r"(?:exactly|unchanged|intact|as\s+(?:they|it)\s+(?:are|is|were|was)|as[\s-]is)\b",
    re.I,
)
# Words naming an operation of the pipeline specification.
_STEP_WORDS: tuple[tuple[str, str], ...] = (
    (r"dedup\w*|duplicates?", "remove_duplicates"),
    (
        r"non[\s-]?null|not[\s-]null|null\s+(?:checks?|validations?)|missing[\s-]value\s+(?:checks?|"
        r"validations?)|required[\s-]value",
        "validate_not_null",
    ),
    (r"ranges?", "validate_range"),
    (r"uniqueness|unique", "validate_unique"),
    (r"allowed[\s-]values?", "validate_allowed_values"),
    (r"casts?|type\s+conversions?|conversions?", "cast_types"),
    (r"filters?|filtering", "filter_rows"),
    (r"trim\w*", "trim_whitespace"),
    (r"renam\w*", "rename_columns"),
    (r"(?:column\s+)?selection|select\w*", "select_columns"),
    (r"fill\w*|imputation|missing[\s-]value\s+handling", "handle_missing"),
)
# "Place select_columns after deduplication and non-null validation" / "Run the cast before
# the range check": a relative order between operations.
_STEP_ORDER = re.compile(
    r"\b(?:place|put|run|apply|perform|position|do|execute)\s+(?:the\s+)?(?P<a>[^.;]{1,60}?)\s+"
    r"(?P<rel>after|before|following|prior\s+to)\s+(?:the\s+)?(?P<b>[^.;]{1,120})",
    re.I,
)


_NO_OTHER_CHANGES = re.compile(
    r"\b(?:do\s+not|don't|never|must\s+not)\s+(?:(?:introduce|add|remove|delete|modify|change|"
    r"alter)\b[\s,]*(?:or\s+|and\s+)?)+(?:any\s+)?(?:other|additional|further)\s+"
    r"(?:transformations?|steps?|operations?)\b",
    re.I,
)


def step_ops(window: str) -> list[str]:
    """Specification operations named in a window ("deduplication and non-null validation")."""
    ops = [op for _, op in _STEP_WORDS if op in window]  # literal op names first
    for pattern, op in _STEP_WORDS:
        if op not in ops and re.search(rf"\b(?:{pattern})\b", window, re.I):
            ops.append(op)
    return ops


_ROW_NOUNS = re.compile(r"\b(?:records?|rows?|entries|transactions?)\b", re.I)
_FINANCIAL = re.compile(
    r"\b(?:financial|monetary|currency|money|price|pricing|revenue|cost)\b", re.I
)
# Name parts of numeric columns that hold money (inference, reported as such).
_FINANCIAL_NAME = re.compile(
    r"amount|price|cost|revenue|discount|tax|fee|total|margin|profit|payment|balance|salary|"
    r"income|spend|charge|refund|subtotal|value|sales$|gross|net",
    re.I,
)
_NO_FAIL = re.compile(
    r"\bwithout\s+(?:failing|stopping|aborting|halting|blocking)\b|\bcontinue\b|"
    r"\b(?:must|should|shall)\s+not\s+(?:fail|stop|abort|halt)\b",
    re.I,
)
_NEG_MUST = re.compile(
    r"(?P<w>[^.;]{0,80}?)\b(?:must|should|shall|can|may|are|is)\s+(?:never|not)\s+be\s+negative"
    r"|(?P<w3>[^.;]{0,80}?)\b(?:must|should|shall)\s+be\s+(?:non-?negative|zero\s+or\s+(?:more|greater))",
    re.I,
)
_NEG_REJECT = re.compile(
    r"\b(?:reject|drop|remove|discard|exclude)\s+(?:rows?\s+|records?\s+)?(?:with\s+)?(?:an?\s+)?"
    r"negative\s+(?P<w>[^.;]{0,60})"
    r"|\b(?:rows?|records?)\s+(?:with|having)\s+(?:an?\s+)?negative\s+(?P<w2>[^.;]{0,60})",
    re.I,
)
_NEG_WHERE = re.compile(
    r"\b(?:reject|drop|remove|discard|exclude)\b[^.;]{0,40}?\bwhere\s+(?P<w>[^.;]{0,60}?)\s+"
    r"(?:is|are)\s+(?:negative|below\s+zero|less\s+than\s+(?:0|zero))\b",
    re.I,
)
_POSITIVE = re.compile(r"(?P<w>[^.;]{0,80}?)\b(?:must|should|shall)\s+be\s+positive\b", re.I)
_BETWEEN = re.compile(
    rf"(?P<w>[^.;]{{0,80}}?)\bbetween\s+(?P<a>{_NUM})\s+and\s+(?P<b>{_NUM})", re.I
)
_UPPER = re.compile(
    rf"(?P<w>[^.;]{{0,80}}?)\b(?:up\s+to|at\s+most|no\s+more\s+than|not\s+exceed(?:ing)?|"
    rf"maximum\s+of|<=)\s*(?P<v>{_NUM})(?!\s*%)",
    re.I,
)
_LOWER = re.compile(
    rf"(?P<w>[^.;]{{0,80}}?)\b(?:at\s+least|no\s+less\s+than|minimum\s+of|>=)\s*(?P<v>{_NUM})(?!\s*%)",
    re.I,
)
_ONE_OF = re.compile(
    r"(?P<w>[^.;]{0,80}?)\b(?:must|should|shall|can\s+only|may\s+only)\s+be\s+"
    r"(?:one\s+of|either|in)\s*:?\s*(?P<v>[^.;]{1,200})",
    re.I,
)
_UNIQUE = re.compile(
    r"(?P<w1>[^.;]{0,80}?)\b(?:must|should|shall)\s+(?:be\s+(?:\w+\s+and\s+)?unique|appear\s+only\s+once)"
    r"|(?P<w2>[^.;]{0,80}?)\bappears?\s+only\s+once",
    re.I,
)
_NO_DUP = re.compile(r"\bno\s+duplicate\s+(?P<w>[^.;]{0,60})", re.I)
_DEDUPE = re.compile(
    r"\b(?:deduplicate|de-duplicate|dedupe|remove\s+(?:exact\s+|all\s+)?duplicates?|"
    r"drop\s+(?:exact\s+|all\s+)?duplicates?)\b(?P<w>[^.;]{0,80})",
    re.I,
)
_TRIM = re.compile(r"\b(?:trim|strip)\b(?P<w>[^.;]{0,100})", re.I)
_FILL = re.compile(
    r"\bfill\s+(?:in\s+)?(?:missing|null|empty|blank)?\s*(?P<w>[^.;]{0,80}?)\s+with\s+"
    r"(?:the\s+)?(?P<v>mean|median|mode|average|most\s+common|'[^']{0,60}'|\"[^\"]{0,60}\"|[\w.-]{1,60})",
    re.I,
)
_RENAME = re.compile(r"\brename\s+(?P<a>[\w ]{1,60}?)\s+(?:to|as)\s+(?P<b>[A-Za-z_]\w{0,62})", re.I)
_ONLY_COLUMNS = re.compile(
    r"\b(?:keep|select|output|return)\s+only\s+(?:the\s+)?(?:columns?\s+|fields?\s+)?(?P<w>[^.;]{1,200})",
    re.I,
)
_DATE_CMP = re.compile(
    r"(?P<w>[^.;]{0,80}?)\b(?P<op>on\s+or\s+after|on\s+or\s+before|after|before|since|from|until|"
    rf"no\s+earlier\s+than|no\s+later\s+than)\s+(?P<v>{_DATE})",
    re.I,
)
_VALUE_LIST = re.compile(
    r"\b(?:only\s+keep|keep\s+only|only\s+include|filter\s+to|only)\b[^.;(]{0,80}\((?P<v>[^)]{1,200})\)",
    re.I,
)
# "orders from DE, FR and IT": a list of code-like tokens (2+ capitals) after from/in.
_CODE_LIST = re.compile(
    r"\b(?:from|in)\s+(?P<v>[A-Z][A-Z0-9_]{1,10}(?:\s*(?:,|\bor\b|\band\b)\s*[A-Z][A-Z0-9_]{1,10})+)\b"
)
_COL_CMP = re.compile(
    r"(?P<op>is\s+not|is\s+one\s+of|not\s+in|greater\s+than\s+or\s+equal\s+to|"
    r"less\s+than\s+or\s+equal\s+to|greater\s+than|more\s+than|less\s+than|equals?|is|in|above|over|"
    r"below|under|==|!=|<>|>=|<=|=|>|<)"
    rf"\s+(?P<v>{_DATE}|{_NUM}|'[^']{{1,60}}'|\"[^\"]{{1,60}}\"|[A-Z][A-Za-z0-9_-]{{0,40}})",
    re.I,
)
_FILTER_LEAD = re.compile(
    r"\b(?:only\s+keep|keep\s+only|keep\s+(?:the\s+)?(?:rows?|records?|orders?|entries)|"
    r"filter(?:\s+(?:to|for|on))?|only\s+include|where)\b",
    re.I,
)
_FAIL_PCT = re.compile(
    r"(?:more\s+than|over|above|exceed(?:s|ing)?)\s+(?P<v>\d{1,3}(?:\.\d{1,2})?)\s*%", re.I
)
_FAIL_WORD = re.compile(r"\b(?:fail|stop|abort|halt|block)\w*", re.I)
_WARN_WORD = re.compile(r"\b(?:warn|warning|alert|flag)\w*", re.I)
# Invalid-value handling of a conversion (validator 1.4.0). "Reject records containing invalid
# Sale_Date values" decides what a cast does with values it cannot convert, which the
# pipeline-level failure policy never decides.
_INVALID_WORDS = re.compile(
    r"\b(?:invalid|unparse?able|non[\s-]?parse?able|malformed|corrupt(?:ed)?|unconvertible|"
    r"cannot\s+be\s+(?:parsed|converted|cast)|fail(?:s|ed)?\s+(?:to\s+)?(?:parse|convert|cast)\w*)\b",
    re.I,
)
_REJECT_INVALID = re.compile(
    r"\b(?:reject|drop|remove|discard|exclude|filter\s+out|throw\s+away|quarantine)\w*\b"
    r"(?P<w>[^.;]{0,160})",
    re.I,
)
_NULL_INVALID = re.compile(
    r"\b(?:set|make|turn|replace|treat|convert|mark|leave)\b(?P<w>[^.;]{0,140}?)\b(?:to|as|with|"
    r"by)\s+(?:a\s+)?(?:null|nulls|missing|empty|blank|nan|none)\b",
    re.I,
)
_FAIL_INVALID = re.compile(
    r"\b(?:fail|stop|abort|halt)\w*\s+(?:the\s+)?(?:whole\s+|entire\s+)?(?:pipeline|run|job|"
    r"execution|process)\b(?P<w>[^.;]{0,160})",
    re.I,
)
# "Do not perform any additional transformations, imputation, filtering or deduplication."
_NEGATED = re.compile(
    r"\b(?:do\s+not|don't|does\s+not|never|must\s+not|shall\s+not|should\s+not|may\s+not|"
    r"without|avoid)\b(?P<w>[^.;]{0,200})",
    re.I,
)
_PROHIBITABLE: tuple[tuple[str, str], ...] = (
    (
        r"imput\w*|fill(?:ing)?\s+(?:in\s+)?(?:any\s+)?(?:missing|null|empty|blank)\w*|"
        r"missing[\s-]value\s+(?:handling|filling|replacement)",
        "handle_missing",
    ),
    (r"filter\w*", "filter_rows"),
    (
        r"de-?dup\w*|(?:remov\w*|drop\w*)\s+(?:of\s+|any\s+|the\s+)?duplicates?|"
        r"duplicate\s+removal",
        "remove_duplicates",
    ),
    (r"trim\w*|whitespace\s+(?:removal|stripping)", "trim_whitespace"),
    (r"renam\w*", "rename_columns"),
)
_OTHER_TRANSFORMS = re.compile(
    r"\b(?:other|additional|further|extra|unrequested|unnecessary|unauthori[sz]ed)\s+"
    r"(?:transformations?|changes?|operations?|steps?|processing|modifications?|cleaning)\b",
    re.I,
)
# "Save the output as sales_clean" (managed output name).
_OUTPUT_NAME = re.compile(
    r"\b(?:save|write|store|export|persist|publish|output)\s+(?:the\s+)?(?:final\s+|cleaned\s+|"
    r"resulting\s+)?(?:output|result|results|dataset|data|table|file)?\s*(?:as|to|into|named|"
    r"called|under)\s+(?:a\s+|the\s+)?(?:new\s+)?(?:(?:managed\s+)?(?:dataset|table|file)\s+)?"
    r"(?:named\s+|called\s+)?[`'\"]?(?P<n>[A-Za-z_][\w.-]{0,80})",
    re.I,
)
_NOT_NAMES = frozenset({"a", "an", "the", "csv", "parquet", "json", "file", "dataset", "table",
                        "output", "it", "follows", "is", "well", "new"})  # fmt: skip


_STRICT = re.compile(
    r"\b(?:fail|stop|abort)\w*\b[^.;]{0,40}\b(?:any|a\s+single|one)\s+(?:invalid|rejected|bad)",
    re.I,
)
_PROHIBIT = re.compile(
    r"(?P<b>[^.;]{0,80}?)\b(?:must\s+not|shall\s+not|may\s+not|never|do\s+not|don't)\s+(?:be\s+)?"
    r"(?P<verb>include|contain|export|output|load|share|expose|keep|store|publish)\w*\b(?P<w>[^.;]{0,120})",
    re.I,
)
_OPERATION_HINT = re.compile(
    r"\b(?:cast|convert|parse|filter|keep\s+only|only\s+keep|remove|drop|delete|exclude|reject|"
    r"dedup\w*|unique|trim|fill|rename|validate|must|shall|never)\b",
    re.I,
)
_MANDATORY = re.compile(
    r"\b(?:must|shall|required|mandatory|never|always|prohibited|not\s+permitted)\b", re.I
)
_RECOMMEND = re.compile(r"\b(?:should|recommended|preferably|ideally|may)\b", re.I)
_EXCEPTION = re.compile(
    r"\b(?:except|unless|other\s+than|excluding|with\s+the\s+exception)\b", re.I
)
_OPS = {
    "is": "eq",
    "equals": "eq",
    "equal": "eq",
    "=": "eq",
    "==": "eq",
    "is not": "ne",
    "!=": "ne",
    "<>": "ne",
    "is one of": "in",
    "in": "in",
    "not in": "not_in",
    "greater than or equal to": "gte",
    ">=": "gte",
    "less than or equal to": "lte",
    "<=": "lte",
    "greater than": "gt",
    "more than": "gt",
    "above": "gt",
    "over": "gt",
    ">": "gt",
    "less than": "lt",
    "below": "lt",
    "under": "lt",
    "<": "lt",
}
_DATE_OPS = {
    "on or after": "gte",
    "since": "gte",
    "from": "gte",
    "no earlier than": "gte",
    "on or before": "lte",
    "until": "lte",
    "no later than": "lte",
    "after": "gt",
    "before": "lt",
}
_NOT_VALUES = {
    "null",
    "missing",
    "empty",
    "blank",
    "unique",
    "present",
    "required",
    "not",
    "a",
    "negative",
    "positive",
    "valid",
    "invalid",
    "zero",
    "duplicated",
    "duplicate",
}


def _cut(window: str | None) -> str:
    """A window after a verb, up to the end of its clause."""
    if not window:
        return ""
    m = _CUT.search(window)
    return window[: m.start()] if m else window


def _cut_back(window: str | None) -> str:
    """A window before a verb: only its last clause."""
    if not window:
        return ""
    last = _CUT.split(window)[-1]
    # "A must be unique and B must never be negative": the window before the second rule holds
    # a completed modal clause about A; only the text after its last "and" names the subject.
    modals = list(re.finditer(r"\b(?:must|should|shall|cannot|can't|never|is|are)\b", last, re.I))
    if modals:
        modal = modals[-1]
        tail = re.split(r"\band\b", last[modal.end() :], flags=re.I)
        if len(tail) > 1:
            return tail[-1]
    return last


def mentions(window: str, names: Sequence[str]) -> list[tuple[int, str]]:
    """Column names in text: case-insensitive whole words, plural s/es/ies allowed, underscores
    matching spaces ("order date" -> order_date)."""
    hits: list[tuple[int, str]] = []
    taken: list[tuple[int, int]] = []
    lowered = window.lower()
    for name in sorted(names, key=len, reverse=True):
        pattern = re.escape(name.lower()).replace("_", "[_ ]")
        if re.search(r"[^aeiou]y$", name.lower()):  # quantity -> quantities, salary -> salaries
            pattern = f"{pattern[:-1]}(?:y|ies)"
        for m in re.finditer(rf"(?<![A-Za-z0-9_]){pattern}(?:e?s)?(?![A-Za-z0-9_])", lowered):
            if any(a <= m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            hits.append((m.start(), name))
    return sorted(hits)


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.;!?])\s+|\n+", text[:MAX_TEXT])
    return [p.strip() for p in parts if p.strip()]


def _num(text: str) -> int | float:
    value = float(text.replace(",", ""))
    return int(value) if value.is_integer() and "." not in text else value


def _literal(text: str) -> Any:
    t = text.strip().strip("'\"")
    if re.fullmatch(_DATE, t):
        return t
    if re.fullmatch(_NUM, t):
        return _num(t)
    return t


def _values(text: str) -> list[Any]:
    cleaned = re.sub(r"\b(?:and|or)\b", ",", text)
    items = [i.strip().strip("'\"`").strip() for i in re.split(r"[,/|]", cleaned)]
    return [_literal(i) for i in items if i and len(i) <= 60][:50]


class _Snap:
    """The minimal snapshot shape ``explicit_columns`` needs (column names only)."""

    def __init__(self, names: list[str]) -> None:
        self.columns = [(n, "string", True) for n in names]


class Extractor:
    def __init__(
        self,
        columns: Sequence[tuple[str, str]],
        *,
        source: Source,
        source_ref: str | None = None,
        policy: bool = False,
        namespace: str | None = None,
    ) -> None:
        self.types = dict(columns)
        self.names = [n for n, _ in columns]
        self.source = source
        self.source_ref = source_ref
        self.namespace = namespace
        self.policy = policy
        self.out: list[Constraint] = []

    def cols(self, window: str | None) -> list[str]:
        return [n for _, n in mentions(window or "", self.names)]

    def after(self, window: str | None) -> list[str]:
        return self.cols(_cut(window))

    def before(self, window: str | None) -> list[str]:
        return self.cols(_cut_back(window))

    def subject(self, window: str | None) -> list[str]:
        """The columns a modal statement is about: "A, B and C must ..." -> [A, B, C]. Only the
        clause after a previous rule in the same window counts, and a list is followed back only
        while its items are bare column names ("Trim names, ID must ..." -> [ID])."""
        if not window:
            return []
        text = window.split(";")[-1]
        modals = list(re.finditer(r"\b(?:must|should|shall|cannot|can't|never)\b", text, re.I))
        if modals:
            text = text[modals[-1].end() :]
            parts = re.split(r"\band\b", text, flags=re.I)
            text = parts[-1] if len(parts) > 1 else ""
        text = re.sub(r"^\s*\d{1,3}[.)]\s*", "", text)
        parts = re.split(r",|\b(?:and|or)\b", text, flags=re.I)
        found: list[str] = []
        for index, part in enumerate(reversed(parts)):
            cols = self.cols(part)
            residue = part
            for name in cols:
                pattern = re.escape(name).replace("_", "[_ ]")
                residue = re.sub(rf"(?i){pattern}(?:e?s)?", " ", residue)
            residue = re.sub(
                r"(?i)\b(?:the|both|all|of|columns?|fields?|values?|either|each|in)\b|[^A-Za-z]",
                "",
                residue,
            )
            if index == 0:
                found = cols + found
                if not cols:
                    break
                continue
            if residue or not cols:
                break
            found = cols + found
        return found

    def financial_columns(self) -> list[str]:
        """Numeric columns whose names suggest money (an inference from names)."""
        return [
            n
            for n, t in self.types.items()
            if t in {"integer", "decimal", "float"} and _FINANCIAL_NAME.search(n.replace("_", " "))
        ]

    def modality(self, sentence: str) -> Modality:
        if not self.policy:
            return "requested"
        if _EXCEPTION.search(sentence):
            return "exception"
        if _MANDATORY.search(sentence):
            return "mandatory"
        if _RECOMMEND.search(sentence):
            return "recommendation"
        return "ambiguous"

    def add(self, kind: ConstraintKind, sentence: str, columns: list[str], **params: Any) -> None:
        ambiguity = params.pop("ambiguity", None)
        signature = (kind, tuple(columns), repr(sorted(params.items())))
        if any(
            (c.kind, tuple(c.columns), repr(sorted(c.params.items()))) == signature
            for c in self.out
        ):
            return
        # The id names one constraint within one extracted text. Callers that extract several
        # texts into one report pass a distinct ``namespace`` per text (validator 1.2.2), so
        # constraints from different texts never share an id; ``source``/``source_ref`` keep
        # the provenance separately.
        if self.namespace:
            stem = self.namespace
        else:
            prefix = {"policy": "POL", "decision": "DEC", "baseline": "BASE"}.get(
                self.source, "REQ"
            )
            stem = f"{prefix}-{self.source_ref}" if self.source_ref else prefix
        self.out.append(
            Constraint(
                id=f"{stem}-{len(self.out) + 1}",
                kind=kind,
                columns=columns,
                params=params,
                text=sentence[:400],
                source=self.source,
                source_ref=self.source_ref,
                modality=self.modality(sentence),
                ambiguity=ambiguity,
            )
        )

    def date_column(self, window: str) -> tuple[str | None, str | None]:
        named = self.before(window)
        if named:
            return named[-1], None
        dated = [n for n, t in self.types.items() if t in {"date", "timestamp"}]
        if len(dated) != 1:
            dated = [n for n in self.names if re.search(r"date|_at$|time", n, re.I)]
        if len(dated) == 1:
            return dated[0], "column inferred: the only date-like column"
        return None, "no single date column could be identified"

    def run(self, text: str) -> list[Constraint]:
        drops, keeps = explicit_columns(text[:MAX_TEXT], _Snap(self.names))  # type: ignore[arg-type]
        previous: list[int] = []  # not_null rules of the previous sentence
        for sentence in sentences(text):
            before = len(self.out)
            if previous and _fail_on_invalid(sentence) and not self.cols(sentence):
                # "Validate that A and B are not null. Fail the pipeline if this validation
                # fails.": the failure behaviour belongs to the previous sentence's rules.
                for i in previous:
                    rule = self.out[i]
                    self.out[i] = rule.model_copy(
                        update={"params": {**rule.params, "action": "fail"}}
                    )
                previous = []
                continue
            self._sentence(sentence)
            previous = [
                i
                for i in range(before, len(self.out))
                if self.out[i].kind == "not_null" and self.out[i].params.get("action") == "reject"
            ]
            if self.policy:
                self._prohibit(sentence)
            mentioned = {n for n in drops + keeps if n.lower() in sentence.lower()}
            if len(self.out) == before and not mentioned and _OPERATION_HINT.search(sentence):
                self.add("unparsed", sentence, self.cols(sentence))
        prohibited = {c for x in self.out if x.kind == "prohibited_column" for c in x.columns}
        for c in drops:
            if c not in prohibited:
                self.add("drop_column", _clause(text, c), [c])
        for c in keeps:
            self.add("keep_column", _clause(text, c), [c])
        named = step_ops(text)  # operations this text asks to add or change
        for i, rule in enumerate(self.out):
            if rule.kind == "preserve_steps" and rule.params.get("others"):
                self.out[i] = rule.model_copy(
                    update={"params": {**rule.params, "except": [*named]}}
                )
        return self.out

    def _sentence(self, s: str) -> None:
        before = len(self.out)
        self._casts(s)
        self._invalid_values(s, before)
        self._nulls(s)
        self._ranges(s)
        self._sets(s)
        self._columns(s)
        self._filters(s)
        self._failure(s)
        self._preserve(s)
        self._prohibited_ops(s, before)
        self._output_name(s)

    def _invalid_values(self, s: str, before: int) -> None:
        """What a conversion does with values it cannot convert, stated in its own sentence."""
        if not _INVALID_WORDS.search(s):
            return
        cast_here = {c for x in self.out[before:] if x.kind == "cast" for c in x.columns}
        on_error: str | None = None
        window = ""
        for regex, value in (
            (_REJECT_INVALID, "reject_row"),
            (_NULL_INVALID, "set_null"),
            (_FAIL_INVALID, "fail_pipeline"),
        ):
            m = regex.search(s)
            if m and _INVALID_WORDS.search(m.group("w") if value != "set_null" else m.group(0)):
                on_error, window = value, m.group(0)
                break
        if on_error is None:
            return
        for c in self.cols(window):
            if c not in cast_here:
                self.add("cast_on_error", s, [c], on_error=on_error)

    def _prohibited_ops(self, s: str, before: int) -> None:
        """Negated operations ("do not filter or deduplicate") and "no other transformations".
        Positive rules the same sentence produced for a prohibited operation are withdrawn."""
        ops: list[str] = []
        others = False
        for m in _NEGATED.finditer(s):
            window = _VALUES_END.split(m.group("w"))[0]
            for pattern, op in _PROHIBITABLE:
                if re.search(rf"\b(?:{pattern})", window, re.I) and op not in ops:
                    ops.append(op)
            others = others or bool(_OTHER_TRANSFORMS.search(window))
        if self.source == "instruction":
            others = False  # a revision freezes the earlier steps instead (preserve_steps)
        if not ops and not others:
            return
        withdrawn = {
            "handle_missing": "fill_missing",
            "filter_rows": "filter",
            "remove_duplicates": "dedupe",
            "trim_whitespace": "trim",
            "rename_columns": "rename",
        }
        kinds = {withdrawn[o] for o in ops}
        self.out[before:] = [c for c in self.out[before:] if c.kind not in kinds]
        self.add("prohibited_operation", s, [], ops=ops, others=others)

    def _output_name(self, s: str) -> None:
        for m in _OUTPUT_NAME.finditer(s):
            name = m.group("n").rstrip(".-")
            if name.lower() in _NOT_NAMES or name in self.names:
                continue
            self.add("output_name", s, [], name=name)
            return

    def _casts(self, s: str) -> None:
        unnamed: list[tuple[str, str | None]] = []
        named: set[str] = set()
        for m in _CAST.finditer(s):
            cols = self.cols(_cut(m.group("w"))) or self.before(m.group("w"))
            target = _TYPES[m.group("t").lower()]
            on_error = _cast_error(s)
            if cols:
                named.add(target)
                for c in cols:
                    self.add("cast", s, [c], type=target, on_error=on_error)
            else:
                unnamed.append((target, on_error))
        for target, on_error in unnamed:
            # "Cast to date (Convert Sale_Date to a date)": the same sentence names the column.
            if target not in named:
                self.add("cast", s, [], type=target, on_error=on_error, ambiguity="no column named")

    def _nulls(self, s: str) -> None:
        for m in _NULL_REJECT.finditer(s):
            verb = "reject" if re.match(r"\s*(?:reject|exclude)", m.group(0), re.I) else "remove"
            for c in self.after(m.group("w")):
                self.add("not_null", s, [c], action=verb)
        for m in _MUST_PRESENT.finditer(s):
            for c in self.subject(m.group("w")) or self.before(m.group("w")):
                self.add("not_null", s, [c], action="reject")
        for m in _NO_NULLS.finditer(s):
            for c in self.subject(m.group("w")):
                self.add("not_null", s, [c], action="reject")
        fail = _fail_on_invalid(s)
        for m in _VALIDATE_PRESENT.finditer(s):
            for c in self.cols(m.group("w")):
                self.add("not_null", s, [c], action="fail" if fail else "reject")

    def _ranges(self, s: str) -> None:
        for m in _NEG_MUST.finditer(s):
            for c in self.before(m.group("w") or m.group("w3")):
                self.add("range", s, [c], min=0, max=None, inclusive=True, mode="validate")
        for m in _NEG_REJECT.finditer(s):
            if m.group("w2") is not None and not re.search(
                r"\b(?:reject|drop|remove|discard|exclude)", s, re.I
            ):
                continue
            for c in self.after(m.group("w") if m.group("w") is not None else m.group("w2")):
                self.add("range", s, [c], min=0, max=None, inclusive=True, mode="validate")
        for m in _NEG_WHERE.finditer(s):
            for c in self.before(m.group("w")):
                self.add("range", s, [c], min=0, max=None, inclusive=True, mode="validate")
        for m in _POSITIVE.finditer(s):
            for c in self.before(m.group("w")):
                self.add("range", s, [c], min=0, max=None, inclusive=False, mode="validate")
        for m in _CMP_MUST.finditer(s):
            value = 0 if m.group("v").lower() == "zero" else _num(m.group("v"))
            op = re.sub(r"\s+", " ", m.group("op").lower())
            lower = op.startswith(("greater", "more"))
            inclusive = "equal" in op
            for c in self.subject(m.group("w")):
                self.add(
                    "range",
                    s,
                    [c],
                    min=value if lower else None,
                    max=None if lower else value,
                    inclusive=inclusive,
                    mode="validate",
                )
        mode = "filter" if re.search(r"\b(?:keep|only|filter)\b", s, re.I) else "validate"
        for m in _BETWEEN.finditer(s):
            cols = self.before(m.group("w"))
            if cols:
                a, b = _num(m.group("a")), _num(m.group("b"))
                self.add(
                    "range", s, cols[-1:], min=min(a, b), max=max(a, b), inclusive=True, mode=mode
                )
        for m in _UPPER.finditer(s):
            cols = self.before(m.group("w"))
            if cols:
                self.add(
                    "range",
                    s,
                    cols[-1:],
                    min=None,
                    max=_num(m.group("v")),
                    inclusive=True,
                    mode=mode,
                )
        for m in _LOWER.finditer(s):
            cols = self.before(m.group("w"))
            if cols:
                self.add(
                    "range",
                    s,
                    cols[-1:],
                    min=_num(m.group("v")),
                    max=None,
                    inclusive=True,
                    mode=mode,
                )

    def _sets(self, s: str) -> None:
        for m in _ONE_OF.finditer(s):
            cols = self.before(m.group("w"))
            if cols:
                listed = _VALUES_END.split(m.group("v"))[0]
                self.add("allowed_values", s, cols[-1:], values=_values(listed), mode="validate")
        for m in _UNIQUE.finditer(s):
            cols = self.before(m.group("w1") or m.group("w2"))
            if cols:
                self.add("unique", s, cols)
        for m in _NO_DUP.finditer(s):
            cols = self.after(m.group("w"))
            if cols:
                self.add("unique", s, cols)
        for m in _DEDUPE.finditer(s):
            window = _VALUES_END.split(m.group("w"))[0]
            keyed = re.search(r"\b(?:by|on|using|based\s+on|per)\b(?P<k>.*)", window, re.I)
            cols = self.cols(keyed.group("k")) if keyed else self.cols(_cut(window))
            exact = bool(
                re.search(r"\b(?:exact|full|entire|identical)\b", m.group(0), re.I)
                or (re.match(r"\s*rows?\b", window, re.I) and not keyed)
                or not cols
            )
            self.add("dedupe", s, [] if exact else cols, exact=exact)

    def _columns(self, s: str) -> None:
        for m in _TRIM.finditer(s):
            cols = self.after(m.group("w"))
            if cols:
                self.add("trim", s, cols)
        for m in _FILL.finditer(s):
            value = m.group("v").strip("'\"")
            strategy = {"mean": "fill_mean", "average": "fill_mean", "median": "fill_median"}.get(
                value.lower(),
                "fill_mode" if re.match(r"mode|most\s+common", value, re.I) else "fill_constant",
            )
            for c in self.after(m.group("w")):
                literal = _literal(value) if strategy == "fill_constant" else None
                self.add("fill_missing", s, [c], strategy=strategy, value=literal)
        for m in _RENAME.finditer(s):
            cols = self.cols(m.group("a"))
            if cols:
                self.add("rename", s, cols[:1], to=m.group("b"))
        for m in _ONLY_COLUMNS.finditer(s):
            window = _VALUES_END.split(m.group("w"))[0]
            cols = self.cols(window)
            if len(cols) >= 2 and not re.search(r"\brows?\b|\brecords?\b|\bwhere\b", window, re.I):
                self.add("output_columns", s, cols)

    def _preserve(self, s: str) -> None:
        """Retention and preservation statements: column presence, unmodified values, records."""
        for m in _PRESERVE_STEPS.finditer(s):
            window = m.group("w")
            if re.search(r"\b(?:all|every)\b", m.group(0), re.I) and not window.strip():
                ops = ["*"]
            else:
                ops = step_ops(m.group(0))
            if ops:
                self.add("preserve_steps", s, [], ops=ops)
                return
        if self.source == "instruction" and _NO_OTHER_CHANGES.search(s):
            # A revision that freezes everything it does not name: compared with the earlier
            # version, except operations this instruction itself names (set in run()).
            self.add("preserve_steps", s, [], ops=["*"], others=True)
            return
        for m in _STEP_ORDER.finditer(s):
            subject, others = step_ops(m.group("a")), step_ops(m.group("b"))
            if len(subject) == 1 and others and subject[0] not in others:
                relation = m.group("rel").lower()
                self.add(
                    "step_order",
                    s,
                    [],
                    op=subject[0],
                    relation="after" if relation in {"after", "following"} else "before",
                    others=others,
                )
        for m in _RETAIN.finditer(s):
            window, rest = m.group("w"), m.group("rest")
            if _VALUE_WORDS.search(window) or m.group("verb").lower() in {
                "unchanged",
                "unmodified",
                "intact",
            }:
                self._preserve_values(s, window)
            elif _ROW_NOUNS.search(window):
                self.add("preserve_rows", s, [], scope=_row_scope(s))
            else:
                for c in self.subject(window):
                    if not re.search(r"\b(?:null|missing|empty|blank)\b", rest, re.I):
                        self.add("keep_column", s, [c])
        for m in _PRESERVE_VERB.finditer(s):
            window = m.group("w")
            if _ROW_NOUNS.search(window.split(" and ")[0]) or re.match(
                r"\s*(?:valid\s+)?(?:records?|rows?|entries|transactions?)\b", window, re.I
            ):
                self.add("preserve_rows", s, [], scope=_row_scope(s))
            if _VALUE_WORDS.search(window):
                self._preserve_values(s, window)

    def _preserve_values(self, s: str, window: str) -> None:
        cols = self.cols(window)
        if cols:
            for c in cols:
                self.add("preserve_values", s, [c])
        elif _FINANCIAL.search(window):
            inferred = self.financial_columns()
            note = "columns inferred from their names (financial)"
            if inferred:
                for c in inferred:
                    self.add("preserve_values", s, [c], ambiguity=note)
            else:
                self.add(
                    "preserve_values",
                    s,
                    [],
                    ambiguity="no column could be identified as financial",
                )
        elif _REMAINING.search(window):
            # "Preserve all other values": the scope is the schema minus what the requirements
            # explicitly change or remove, resolved by the engine (engine.resolve_remaining).
            # Unresolved, it stays ambiguous and needs review.
            self.add(
                "preserve_values",
                s,
                [],
                scope="remaining",
                ambiguity="the remaining values could not be derived from the schema and the "
                "requested changes",
            )
        else:
            self.add("preserve_values", s, [], ambiguity="the values to preserve are not named")

    def _filters(self, s: str) -> None:
        if not _FILTER_LEAD.search(s):
            return
        for m in _DATE_CMP.finditer(s):
            col, note = self.date_column(m.group("w"))
            raw = re.sub(r"\s+", " ", m.group("op").lower())
            if raw in {"since", "from", "until"}:
                note = (note + "; " if note else "") + "inclusive boundary assumed"
            self.add(
                "filter",
                s,
                [col] if col else [],
                operator=_DATE_OPS[raw],
                value=m.group("v"),
                ambiguity=note,
            )
        for m in _VALUE_LIST.finditer(s):
            values = _values(m.group("v"))
            if len(values) >= 2 and all(isinstance(v, str) for v in values):
                cols = self.before(s[: m.start("v")])
                self.add(
                    "filter",
                    s,
                    cols[-1:],
                    operator="in",
                    value=values,
                    ambiguity=None if cols else "column inferred from the plan's value set",
                )
        for m in _CODE_LIST.finditer(s):
            values = _values(m.group("v"))
            if len(values) >= 2 and not any(
                c.kind == "filter" and c.params.get("value") == values for c in self.out
            ):
                cols = self.before(s[: m.start()])
                cols = [c for c in cols if self.types.get(c) == "string"][-1:]
                self.add(
                    "filter",
                    s,
                    cols,
                    operator="in",
                    value=values,
                    ambiguity=None if cols else "column inferred from the plan's value set",
                )
        for start, name in mentions(s, self.names):
            rest = s[start + len(name) :][:80]
            rest = re.sub(r"^(?:e?s)?\s+", "", rest)
            cmp = _COL_CMP.match(rest)
            if not cmp:
                continue
            op = _OPS.get(re.sub(r"\s+", " ", cmp.group("op").lower()))
            if op is None:
                continue
            value: Any = _literal(cmp.group("v"))
            if isinstance(value, str) and value.lower() in _NOT_VALUES:
                continue
            if op in {"in", "not_in"}:
                value = _values(_VALUES_END.split(rest[cmp.start("v") :])[0])
            self.add("filter", s, [name], operator=op, value=value)

    def _failure(self, s: str) -> None:
        if (
            re.search(r"\b(?:invalid|bad|failing)\b[^.;]{0,40}\breject\w*|\breject\w*", s, re.I)
            and _NO_FAIL.search(s)
            and not _FAIL_PCT.search(s)
        ):
            self.add(
                "failure_policy", s, [], mode="reject_and_continue", percent=None, no_fail=True
            )
            return
        if _STRICT.search(s):
            self.add("failure_policy", s, [], mode="strict", percent=None)
            return
        m = _FAIL_PCT.search(s)
        if m and re.search(r"\b(?:reject\w*|invalid|rows?|records?)\b", s, re.I):
            pct = float(m.group("v"))
            if _FAIL_WORD.search(s):
                self.add(
                    "failure_policy", s, [], mode="reject_and_fail_above_threshold", percent=pct
                )
            elif _WARN_WORD.search(s):
                self.add("failure_policy", s, [], mode="reject_and_warn", percent=pct)

    def _prohibit(self, s: str) -> None:
        for m in _PROHIBIT.finditer(s):
            window = _cut(m.group("w"))
            if re.search(
                r"\b(?:rows?|records?|duplicates?|negative|nulls?|empty|missing)\b", window, re.I
            ):
                continue
            for c in self.cols(window) or self.before(m.group("b")):
                self.add("prohibited_column", s, [c])


def _cast_error(sentence: str) -> str | None:
    """The invalid-value behaviour a conversion sentence states, if any."""
    if _CAST_FAIL.search(sentence):
        return "reject_row"
    m = _REJECT_INVALID.search(sentence)
    if m and _INVALID_WORDS.search(m.group("w")):
        return "reject_row"
    m = _NULL_INVALID.search(sentence)
    if m and _INVALID_WORDS.search(m.group(0)):
        return "set_null"
    m = _FAIL_INVALID.search(sentence)
    if m and _INVALID_WORDS.search(m.group("w")):
        return "fail_pipeline"
    return None


def _fail_on_invalid(sentence: str) -> bool:
    """A conditional run failure tied to a validation (never a percentage threshold, which is
    the pipeline-level failure policy)."""
    if _FAIL_PCT.search(sentence):
        return False
    if _OTHERWISE_FAIL.search(sentence):
        return True
    m = _FAIL_ON_INVALID.search(sentence)
    if not m:
        return False
    cond = m.group("cond")
    return bool(
        _BACK_REFERENCE.search(cond)
        or re.search(r"\b(?:null|missing|empty|blank|invalid|fails?|violat\w*)\b", cond, re.I)
    )


def _row_scope(sentence: str) -> str:
    return "valid" if re.search(r"\bvalid\b", sentence, re.I) else "all"


def _clause(text: str, column: str) -> str:
    for s in sentences(text):
        if column.lower() in s.lower():
            return s
    return column


def extract(
    text: str | None,
    columns: Sequence[tuple[str, str]],
    *,
    source: Source,
    source_ref: str | None = None,
    policy: bool = False,
    namespace: str | None = None,
) -> list[Constraint]:
    if not text or not text.strip():
        return []
    return Extractor(
        columns, source=source, source_ref=source_ref, policy=policy, namespace=namespace
    ).run(text)
