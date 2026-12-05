"""Record-level data intelligence (Milestone 4.1).

Pure and deterministic: input is a bounded sample of an authorised dataset (raw CSV text per
cell, ``None`` for the pandas NA tokens M1 profiling uses) plus the M1 full-file statistics;
output is an ``IntelligenceReport`` of aggregates. No I/O, no clock other than the time budget,
no model. Called from a worker thread by ``app.services.intelligence``.

Search is bounded, never exhaustive: candidate columns are pruned by cardinality and a small
probe before any full check, every candidate check is counted against ``Budget.max_checks``, and
the time budget is checked between candidates. When a budget runs out, the remaining phases are
skipped and listed in ``report.incomplete``; nothing is claimed for them.

Claims are graded (see ``models``): a composite column is ``record_verified`` only when every
analysed row with all values present is reproduced exactly from its parts; correlation and
outlier fences are ``statistical`` and never justify deletion on their own.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from itertools import combinations, permutations
from typing import Any

import numpy as np
import pandas as pd

from app.intelligence.models import (
    Basis,
    ColumnProfile,
    Coverage,
    DataFinding,
    Evidence,
    IntelligenceReport,
    Level,
    Semantic,
    Severity,
)

NUMERIC = frozenset({"integer", "float", "decimal"})
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d{1,6})?$")
_OTHER_DATE = re.compile(r"^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$|^\d{4}/\d{1,2}/\d{1,2}$")
_BOOL_TOKENS = frozenset({"true", "false", "yes", "no", "y", "n", "t", "f", "0", "1"})
_SEPARATOR = re.compile(r"^[^A-Za-z0-9]{0,3}$")

ID_TOKENS = frozenset({"id", "key", "uuid", "guid", "code", "sku", "number", "no", "num", "ref"})
CURRENCY_TOKENS = frozenset(
    {
        "price", "cost", "amount", "revenue", "sales", "total", "fee", "charge", "payment",
        "income", "spend", "profit", "usd", "eur", "gbp", "value", "subtotal", "tax",
    }
)  # fmt: skip
PERCENT_TOKENS = frozenset(
    {"pct", "percent", "percentage", "rate", "ratio", "discount", "share", "margin"}
)
QUANTITY_TOKENS = frozenset({"qty", "quantity", "count", "units", "sold", "volume"})
COMBINER_TOKENS = frozenset({"and", "by", "x", "with", "plus"})


def name_tokens(name: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return [t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t]


@dataclass(frozen=True)
class Budget:
    """Resource bounds of one analysis (settings ``INTELLIGENCE_*``)."""

    max_rows: int = 50_000
    max_columns: int = 200
    max_checks: int = 20_000
    time_seconds: float = 10.0
    max_findings: int = 150

    def key(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:16]


@dataclass
class FullStats:
    """M1 statistics computed over every row at upload (``datasets.quality_metadata``)."""

    row_count: int | None
    duplicate_rows: int | None = None
    null_pct: dict[str, float] = field(default_factory=dict)
    distinct: dict[str, int] = field(default_factory=dict)


@dataclass
class Sample:
    """Analysed rows: ``values[col]`` is an object array of raw strings with ``None`` for NA."""

    columns: list[tuple[str, str, bool]]
    values: dict[str, np.ndarray[Any, Any]]
    rows: int
    method: str  # all_rows | systematic_sample | partial_scan
    description: str


class _Clock:
    def __init__(self, budget: Budget) -> None:
        self.budget = budget
        self.started = time.perf_counter()
        self.checks = 0
        self.incomplete: list[str] = []

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 1)

    def ok(self, phase: str, cost: int = 0) -> bool:
        """Spend ``cost`` candidate checks; False (and record why) once a budget is exhausted."""
        if time.perf_counter() - self.started > self.budget.time_seconds:
            self._stop(f"{phase}: time budget of {self.budget.time_seconds:g}s reached")
            return False
        if self.checks + cost > self.budget.max_checks:
            self._stop(f"{phase}: candidate-check budget of {self.budget.max_checks} reached")
            return False
        self.checks += cost
        return True

    def _stop(self, reason: str) -> None:
        if reason not in self.incomplete:
            self.incomplete.append(reason)


class _Ctx:
    def __init__(self, sample: Sample, stats: FullStats, clock: _Clock) -> None:
        self.sample = sample
        self.stats = stats
        self.clock = clock
        self.types = {n: t for n, t, _ in sample.columns}
        self.raw = sample.values
        self.present = {
            c: np.array([v is not None for v in a], dtype=bool) for c, a in self.raw.items()
        }
        self.stripped = {
            c: np.array([v.strip() if v is not None else None for v in a], dtype=object)
            for c, a in self.raw.items()
        }
        self.numeric: dict[str, np.ndarray[Any, Any]] = {}
        for name, type_ in self.types.items():
            if type_ in NUMERIC:
                series = pd.to_numeric(
                    pd.Series(self.stripped[name], dtype=object), errors="coerce"
                )
                self.numeric[name] = series.to_numpy(dtype=float, na_value=np.nan)
        self.findings: list[DataFinding] = []
        self.semantic: dict[str, tuple[Semantic, Basis]] = {}
        self.fds: list[tuple[str, str, int, int]] = []

    def sample_coverage(self) -> Coverage:
        return Coverage(
            method=self.sample.method,
            rows_total=self.stats.row_count,
            rows_analyzed=self.sample.rows,
            sampled=self.sample.method != "all_rows",
        )

    def full_coverage(self) -> Coverage:
        rows = self.stats.row_count or self.sample.rows
        return Coverage(method="all_rows", rows_total=rows, rows_analyzed=rows, sampled=False)

    def sample_limits(self) -> list[str]:
        if self.sample.method == "all_rows":
            return []
        return [
            f"Checked on {self.sample.rows} of {self.stats.row_count} rows "
            f"({self.sample.description}); not verified for the remaining rows."
        ]

    def distinct(self, col: str) -> int:
        if col in self.stats.distinct:
            return int(self.stats.distinct[col])
        return len(set(self.raw[col][self.present[col]].tolist()))

    def sample_distinct(self, col: str) -> int:
        return len(set(self.raw[col][self.present[col]].tolist()))

    def add(self, **kwargs: Any) -> None:
        self.findings.append(DataFinding(**kwargs))


def _pct(part: int | float, whole: int | float) -> float:
    return round(100.0 * part / whole, 2) if whole else 0.0


# --------------------------------------------------------------------------------------------
# Phase A: single-column analysis
# --------------------------------------------------------------------------------------------


def _column_phase(ctx: _Ctx) -> None:
    rows = ctx.sample.rows
    for name, type_ in ctx.types.items():
        if not ctx.clock.ok("per-column analysis"):
            return
        present = ctx.present[name]
        nonnull = int(present.sum())
        values = ctx.stripped[name][present]
        tokens = set(name_tokens(name))
        distinct = ctx.distinct(name)
        # Constant / near-constant
        if distinct == 1 and nonnull:
            ctx.add(
                id=f"constant:{name}",
                kind="constant_column",
                title=f"{name} has a single value",
                columns=[name],
                basis="record_verified",
                severity="medium",
                confidence="high" if name in ctx.stats.distinct else "medium",
                evidence=[Evidence(label="distinct non-null values", value=1)],
                coverage=ctx.full_coverage()
                if name in ctx.stats.distinct
                else ctx.sample_coverage(),
                limitations=[] if name in ctx.stats.distinct else ctx.sample_limits(),
                suggested_action="Drop it if no consumer relies on the constant.",
            )
        elif nonnull >= 50 and distinct > 1:
            top = Counter(values.tolist()).most_common(1)[0][1]
            if top / nonnull >= 0.98:
                ctx.add(
                    id=f"near_constant:{name}",
                    kind="near_constant_column",
                    title=f"{name} is nearly constant",
                    columns=[name],
                    basis="record_verified",
                    severity="low",
                    confidence="medium",
                    evidence=[
                        Evidence(
                            label="share of the most frequent value (%)", value=_pct(top, nonnull)
                        )
                    ],
                    coverage=ctx.sample_coverage(),
                    limitations=ctx.sample_limits(),
                    suggested_action="Low variance: of little use as a feature; review before "
                    "dropping.",
                )
        # Missing values (full-file M1 statistics when available)
        null_pct = ctx.stats.null_pct.get(name)
        full = null_pct is not None
        if null_pct is None:
            null_pct = _pct(rows - nonnull, rows)
        if null_pct and null_pct > 0:
            mostly = null_pct >= 95.0
            ctx.add(
                id=f"{'mostly_missing' if mostly else 'missing'}:{name}",
                kind="mostly_missing" if mostly else "missing_values",
                title=f"{name} is {null_pct:g}% missing",
                columns=[name],
                basis="record_verified",
                severity="high" if mostly else ("medium" if null_pct >= 5 else "low"),
                confidence="high" if full else "medium",
                evidence=[Evidence(label="missing (%)", value=null_pct)],
                coverage=ctx.full_coverage() if full else ctx.sample_coverage(),
                limitations=[] if full else ctx.sample_limits(),
                suggested_action="Choose a missing-value strategy for the objective; nothing is "
                "imputed automatically.",
            )
        if type_ == "string" and nonnull:
            _string_column(ctx, name, values, nonnull, tokens)
        elif type_ in NUMERIC and nonnull:
            _numeric_column(ctx, name, tokens)


def _string_column(
    ctx: _Ctx, name: str, values: np.ndarray[Any, Any], nonnull: int, tokens: set[str]
) -> None:
    raw = ctx.raw[name][ctx.present[name]]
    padded = int(sum(1 for r, s in zip(raw.tolist(), values.tolist(), strict=True) if r != s))
    if padded:
        merged = len(set(raw.tolist())) - len(set(values.tolist()))
        ctx.add(
            id=f"whitespace:{name}",
            kind="whitespace_padding",
            title=f"{name} has leading or trailing whitespace",
            columns=[name],
            basis="record_verified",
            severity="low",
            confidence="high",
            evidence=[
                Evidence(label="values with padding", value=padded),
                Evidence(label="distinct values that merge after trimming", value=merged),
            ],
            coverage=ctx.sample_coverage(),
            limitations=ctx.sample_limits(),
            suggested_action="Trim whitespace.",
        )
    distinct = len(set(values.tolist()))
    lowered = len({v.lower() for v in values.tolist()})
    if lowered < distinct:
        ctx.add(
            id=f"case:{name}",
            kind="inconsistent_case",
            title=f"{name} has values that differ only by letter case",
            columns=[name],
            basis="record_verified",
            severity="low",
            confidence="high",
            evidence=[
                Evidence(label="distinct values that merge ignoring case", value=distinct - lowered)
            ],
            coverage=ctx.sample_coverage(),
            limitations=ctx.sample_limits(),
            suggested_action="Normalise letter case (not an allowlisted operation yet).",
        )
    as_list = values.tolist()
    profile = _date_profile(as_list)
    iso_shaped = profile["iso_date"] + profile["iso_ts"]
    if iso_shaped / nonnull >= 0.95:
        _iso_date_column(ctx, name, as_list, nonnull, profile)
        return
    if profile["other_format"] / nonnull >= 0.95:
        _non_iso_date_column(ctx, name, nonnull, profile, partial=False)
        return
    valid = profile["valid_iso"]
    if valid >= PARTIAL_DATE_MIN_VALUES and valid / nonnull >= PARTIAL_DATE_MIN_SHARE:
        _partial_date_column(ctx, name, nonnull, profile, tokens)
        return
    shaped = iso_shaped + profile["other_format"]
    if (
        profile["other_format"] >= PARTIAL_DATE_MIN_VALUES
        and shaped / nonnull >= PARTIAL_DATE_MIN_SHARE
    ):
        _non_iso_date_column(ctx, name, nonnull, profile, partial=True)
        return
    distinct_full = ctx.distinct(name)
    ratio = distinct_full / max(ctx.stats.row_count or nonnull, 1)
    if tokens & ID_TOKENS:
        sem: Semantic = "identifier" if ratio >= 0.98 else "code"
        ctx.semantic[name] = (sem, "name_heuristic" if sem == "code" else "record_verified")
        return
    if {v.lower() for v in as_list} <= _BOOL_TOKENS and distinct <= 4:
        ctx.semantic[name] = ("boolean_text", "record_verified")
        return
    mean_len = sum(len(v) for v in as_list) / nonnull
    if mean_len > 40 and ratio > 0.5:
        ctx.semantic[name] = ("free_text", "record_verified")
    elif distinct_full <= 50 and distinct_full <= max(0.2 * nonnull, 2):
        ctx.semantic[name] = ("categorical", "record_verified")


# A text column is a partial date candidate when at least this share of its non-null values (and
# at least this many values) are valid ISO dates or timestamps. Name tokens never decide it; they
# only raise the stated confidence.
PARTIAL_DATE_MIN_SHARE = 0.5
PARTIAL_DATE_MIN_VALUES = 5
DATE_NAME_TOKENS = frozenset(
    {"date", "time", "timestamp", "datetime", "day", "dt", "ts", "at", "on", "created",
     "updated", "modified", "when", "dob", "birthday", "period", "month", "year"}
)  # fmt: skip


def _date_profile(values: list[str]) -> dict[str, int]:
    """Classify non-null text values by date shape, counting only (no value is kept).

    ``valid_iso``: ISO-8601 dates/timestamps that are real calendar dates (what ``cast_types``
    accepts); ``invalid_calendar``: ISO-shaped but impossible (2023-02-30);
    ``other_format``: d/m/y-style values the ISO cast rejects, of which ``ambiguous`` could be
    read either day-first or month-first; ``non_date``: everything else.
    """
    out = dict.fromkeys(
        ("iso_date", "iso_ts", "valid_iso", "valid_ts", "invalid_calendar", "other_format",
         "ambiguous", "non_date"),
        0,
    )  # fmt: skip
    iso: list[str] = []
    for v in values:
        if _ISO_DATE.match(v):
            out["iso_date"] += 1
            iso.append(v)
        elif _ISO_TS.match(v):
            out["iso_ts"] += 1
            iso.append(v.replace("T", " ").split(".")[0])
        elif _OTHER_DATE.match(v):
            out["other_format"] += 1
            parts = re.split(r"[/.-]", v)
            if len(parts[0]) <= 2 and int(parts[0]) <= 12 and int(parts[1]) <= 12:
                out["ambiguous"] += 1
        else:
            out["non_date"] += 1
    if iso:
        series = pd.Series(iso, dtype=object)
        dates = pd.to_datetime(series, format="%Y-%m-%d", errors="coerce")
        stamps = pd.to_datetime(series, format="%Y-%m-%d %H:%M:%S", errors="coerce")
        ok_date = dates.notna()
        ok_ts = stamps.notna()
        out["valid_iso"] = int((ok_date | ok_ts).sum())
        out["valid_ts"] = int(ok_ts.sum())
        out["invalid_calendar"] = len(iso) - out["valid_iso"]
    return out


def _share(part: int, whole: int) -> str:
    return f"{part} of {whole} ({100 * part / whole:.1f}%)" if whole else "0"


def _date_breakdown(profile: dict[str, int], nonnull: int) -> list[Evidence]:
    rows = [
        Evidence(label="valid ISO dates/timestamps", value=_share(profile["valid_iso"], nonnull)),
        Evidence(
            label="ISO-shaped but not a real date",
            value=_share(profile["invalid_calendar"], nonnull),
        ),
        Evidence(
            label="other date formats (not ISO)", value=_share(profile["other_format"], nonnull)
        ),
        Evidence(label="of which day/month order ambiguous", value=profile["ambiguous"]),
        Evidence(label="values that are not dates", value=_share(profile["non_date"], nonnull)),
    ]
    return [e for e in rows if e.value not in (0, "0") and not str(e.value).startswith("0 of")]


def _date_counts(profile: dict[str, int], nonnull: int) -> dict[str, Any]:
    return {
        "non_null": nonnull,
        "valid": profile["valid_iso"],
        "invalid_calendar": profile["invalid_calendar"],
        "other_format": profile["other_format"],
        "ambiguous": profile["ambiguous"],
        "non_date": profile["non_date"],
    }


def _iso_date_column(
    ctx: _Ctx, name: str, as_list: list[str], nonnull: int, profile: dict[str, int]
) -> None:
    is_ts = profile["iso_ts"] > profile["iso_date"]
    fmt = "%Y-%m-%d %H:%M:%S" if is_ts else "%Y-%m-%d"
    candidates = [v.replace("T", " ").split(".")[0] for v in as_list] if is_ts else as_list
    parsed = pd.to_datetime(pd.Series(candidates, dtype=object), format=fmt, errors="coerce")
    valid = int(parsed.notna().sum())
    years = parsed.dropna().dt.year
    suspicious = int(((years < 1900) | (years > 2100)).sum())
    ctx.semantic[name] = ("timestamp_text" if is_ts else "date_text", "record_verified")
    ctx.add(
        id=f"semantic:{name}",
        kind="semantic_type",
        title=f"{name} holds ISO {'timestamps' if is_ts else 'dates'} stored as text",
        columns=[name],
        basis="record_verified",
        severity="medium",
        confidence="high" if valid == nonnull else "medium",
        evidence=[
            Evidence(label="values parsing as ISO-8601", value=valid),
            Evidence(label="non-null values checked", value=nonnull),
            Evidence(label="unparseable values", value=nonnull - valid),
        ],
        coverage=ctx.sample_coverage(),
        limitations=ctx.sample_limits(),
        suggested_action=f"Cast to {'timestamp' if is_ts else 'date'}.",
        details={
            "semantic": "timestamp_text" if is_ts else "date_text",
            "unparseable": nonnull - valid,
            "counts": _date_counts(profile, nonnull),
        },
    )
    if suspicious:
        ctx.add(
            id=f"suspicious_dates:{name}",
            kind="suspicious_dates",
            title=f"{name} has dates outside 1900-2100",
            columns=[name],
            basis="record_verified",
            severity="medium",
            confidence="high",
            evidence=[Evidence(label="dates outside 1900-2100", value=suspicious)],
            coverage=ctx.sample_coverage(),
            limitations=ctx.sample_limits(),
            suggested_action="Inspect the source; possibly placeholder dates.",
        )


def _partial_date_column(
    ctx: _Ctx, name: str, nonnull: int, profile: dict[str, int], tokens: set[str]
) -> None:
    is_ts = profile["valid_ts"] * 2 > profile["valid_iso"]
    to = "timestamp" if is_ts else "date"
    valid = profile["valid_iso"]
    bad = nonnull - valid
    share = valid / nonnull
    named = bool(tokens & DATE_NAME_TOKENS)
    confidence: Level = "medium" if share >= 0.8 or named else "low"
    ctx.semantic[name] = ("timestamp_text" if is_ts else "date_text", "record_verified")
    ctx.add(
        id=f"semantic:{name}",
        kind="semantic_type",
        title=f"{name} holds ISO {to}s stored as text; {bad} of {nonnull} values "
        f"({_pct(bad, nonnull)}%) are not valid {to}s",
        columns=[name],
        basis="record_verified",
        severity="high",
        confidence=confidence,
        evidence=[
            *_date_breakdown(profile, nonnull),
            Evidence(label="non-null values checked", value=nonnull),
            Evidence(
                label="column name suggests a date (supporting only)",
                value="yes" if named else "no",
            ),
        ],
        coverage=ctx.sample_coverage(),
        limitations=[
            *ctx.sample_limits(),
            "Classified from value shapes: a value counts as valid only when it is a real ISO-8601 "
            "calendar date or timestamp. The invalid values are counted, never shown.",
            "A cast changes the column type; you decide whether invalid values reject their row, "
            "become null, or the column stays text.",
        ],
        suggested_action=f"Decide how to treat invalid values before casting to {to}.",
        details={
            "semantic": "timestamp_text" if is_ts else "date_text",
            "unparseable": bad,
            "partial": True,
            "counts": _date_counts(profile, nonnull),
        },
    )


def _non_iso_date_column(
    ctx: _Ctx, name: str, nonnull: int, profile: dict[str, int], *, partial: bool
) -> None:
    ctx.semantic[name] = ("date_text", "record_verified")
    mixed = profile["iso_date"] + profile["iso_ts"] > 0
    ctx.add(
        id=f"non_iso_dates:{name}",
        kind="non_iso_dates",
        title=f"{name} holds dates in "
        + ("mixed formats" if mixed else "a non-ISO format")
        + (" with some values that are not dates" if profile["non_date"] else ""),
        columns=[name],
        basis="record_verified",
        severity="medium",
        confidence="low" if partial else "medium",
        evidence=[
            Evidence(label="values matching d/m/y-style patterns", value=profile["other_format"]),
            *_date_breakdown(profile, nonnull),
        ],
        coverage=ctx.sample_coverage(),
        limitations=[
            *ctx.sample_limits(),
            "Day/month order cannot be determined from the pattern alone.",
        ],
        suggested_action="Convert to ISO-8601 upstream; PipelineSpec casts parse ISO dates only.",
        details={"counts": _date_counts(profile, nonnull), "partial": partial},
    )


def _numeric_column(ctx: _Ctx, name: str, tokens: set[str]) -> None:
    data = ctx.numeric[name]
    finite = data[np.isfinite(data)]
    if finite.size == 0:
        return
    distinct = ctx.distinct(name)
    ratio = distinct / max(ctx.stats.row_count or finite.size, 1)
    if tokens & ID_TOKENS:
        ctx.semantic[name] = ("identifier" if ratio >= 0.98 else "code", "name_heuristic")
        return  # identifiers are not measures: no range/outlier analysis
    lo = float(finite.min())
    if tokens & PERCENT_TOKENS and not tokens & {"price", "amount", "cost"}:
        within_1 = float(np.mean((finite >= 0) & (finite <= 1)))
        within_100 = float(np.mean((finite >= 0) & (finite <= 100)))
        scale = 1 if within_1 >= 0.95 else (100 if within_100 >= 0.95 else None)
        if scale is not None:
            ctx.semantic[name] = ("percentage", "record_verified")
            outside = int(np.sum((finite < 0) | (finite > scale)))
            evidence = [
                Evidence(label="scale", value="fraction 0-1" if scale == 1 else "percent 0-100"),
                Evidence(label="values outside the scale", value=outside),
            ]
            if outside:
                ctx.add(
                    id=f"percent_range:{name}",
                    kind="out_of_range_percentage",
                    title=f"{name} has values outside 0-{scale}",
                    columns=[name],
                    basis="record_verified",
                    severity="medium",
                    confidence="medium",
                    evidence=evidence,
                    coverage=ctx.sample_coverage(),
                    limitations=ctx.sample_limits(),
                    suggested_action=f"Validate the range 0-{scale} (rejects rows).",
                    details={"scale": scale},
                )
            else:
                ctx.add(
                    id=f"semantic:{name}",
                    kind="semantic_type",
                    title=f"{name} looks like a percentage ({'0-1' if scale == 1 else '0-100'})",
                    columns=[name],
                    basis="record_verified",
                    severity="info",
                    confidence="medium",
                    evidence=evidence,
                    coverage=ctx.sample_coverage(),
                    limitations=[
                        *ctx.sample_limits(),
                        "Scale inferred from the name and observed range.",
                    ],
                    suggested_action=f"Optionally enforce the range 0-{scale}.",
                    details={"semantic": "percentage", "scale": scale},
                )
    elif tokens & CURRENCY_TOKENS:
        ctx.semantic[name] = ("currency", "name_heuristic")
    else:
        ctx.semantic[name] = ("measure", "record_verified")
    if lo < 0 and tokens & (CURRENCY_TOKENS | QUANTITY_TOKENS):
        negatives = int(np.sum(finite < 0))
        ctx.add(
            id=f"negative:{name}",
            kind="negative_values",
            title=f"{name} has negative values",
            columns=[name],
            basis="record_verified",
            severity="medium",
            confidence="high",
            evidence=[Evidence(label="negative values", value=negatives)],
            coverage=ctx.sample_coverage(),
            limitations=[*ctx.sample_limits(), "Negatives may be legitimate (returns, refunds)."],
            suggested_action="Confirm whether negatives are valid before rejecting them.",
        )
    if finite.size >= 30:
        q1, q3 = (float(x) for x in np.percentile(finite, [25, 75]))
        iqr = q3 - q1
        if iqr > 0:
            low, high = q1 - 3 * iqr, q3 + 3 * iqr
            outliers = int(np.sum((finite < low) | (finite > high)))
            if outliers:
                ctx.add(
                    id=f"outliers:{name}",
                    kind="outliers",
                    title=f"{name} has extreme values",
                    columns=[name],
                    basis="statistical",
                    severity="low",
                    confidence="medium",
                    evidence=[
                        Evidence(label="values beyond 3 x IQR fences", value=outliers),
                        Evidence(label="lower fence", value=round(low, 4)),
                        Evidence(label="upper fence", value=round(high, 4)),
                    ],
                    coverage=ctx.sample_coverage(),
                    limitations=[
                        *ctx.sample_limits(),
                        "A statistical fence, not a business rule: extreme values can be valid.",
                    ],
                    suggested_action="Inspect; nothing is removed automatically.",
                )


# --------------------------------------------------------------------------------------------
# Phase B: rows and missing-value patterns
# --------------------------------------------------------------------------------------------


def _row_phase(ctx: _Ctx) -> None:
    dup = ctx.stats.duplicate_rows
    full = dup is not None
    if dup is None and ctx.clock.ok("duplicate rows", 1):
        frame = pd.DataFrame({c: ctx.raw[c] for c in ctx.types})
        dup = int(frame.duplicated().sum())
    if dup:
        ctx.add(
            id="duplicate_rows",
            kind="duplicate_rows",
            title=f"{dup} exact duplicate row(s)",
            columns=[],
            basis="record_verified",
            severity="medium",
            confidence="high" if full else "medium",
            evidence=[Evidence(label="rows identical to an earlier row", value=dup)],
            coverage=ctx.full_coverage() if full else ctx.sample_coverage(),
            limitations=[] if full else ctx.sample_limits(),
            suggested_action="Remove exact duplicates (rows are removed).",
        )
    with_nulls = [c for c in ctx.types if 0 < int((~ctx.present[c]).sum()) < ctx.sample.rows][:30]
    for a, b in combinations(with_nulls, 2):
        if not ctx.clock.ok("missing-value patterns", 1):
            return
        ma, mb = ~ctx.present[a], ~ctx.present[b]
        union = int((ma | mb).sum())
        inter = int((ma & mb).sum())
        if union and inter / union >= 0.9 and inter >= max(5, 0.01 * ctx.sample.rows):
            ctx.add(
                id=f"co_missing:{a}|{b}",
                kind="co_missing",
                title=f"{a} and {b} are missing together",
                columns=[a, b],
                basis="record_verified",
                severity="info",
                confidence="medium",
                evidence=[
                    Evidence(label="rows missing both", value=inter),
                    Evidence(label="overlap of missing rows (%)", value=_pct(inter, union)),
                ],
                coverage=ctx.sample_coverage(),
                limitations=ctx.sample_limits(),
                suggested_action="Likely one upstream cause; handle both columns the same way.",
            )


# --------------------------------------------------------------------------------------------
# Phase C: column relationships (duplicates, encodings, functional dependencies)
# --------------------------------------------------------------------------------------------


def _relationship_phase(ctx: _Ctx) -> None:
    rows = ctx.sample.rows
    codes: dict[str, np.ndarray[Any, Any]] = {}
    card: dict[str, int] = {}
    for name in ctx.types:
        c, uniques = pd.factorize(pd.Series(ctx.stripped[name], dtype=object))
        codes[name] = np.asarray(c, dtype=np.int64)
        card[name] = len(uniques)
    columns = [c for c in ctx.types if card[c] >= 2]
    # Duplicate columns: identical raw values (and missing in the same rows).
    duplicates: set[str] = set()
    for a, b in combinations(columns, 2):
        if card[a] != card[b] or not ctx.clock.ok("duplicate columns", 1):
            continue
        if np.array_equal(ctx.raw[a], ctx.raw[b]):
            duplicates.add(b)
            ctx.add(
                id=f"duplicate_column:{b}",
                kind="duplicate_column",
                title=f"{b} is identical to {a}",
                columns=[b],
                related=[a],
                basis="record_verified",
                severity="medium",
                confidence="high" if ctx.sample.method == "all_rows" else "medium",
                evidence=[Evidence(label="rows compared", value=rows)],
                coverage=ctx.sample_coverage(),
                limitations=ctx.sample_limits(),
                suggested_action=f"Drop {b}; {a} holds the same values.",
            )
    # Encodings and dependencies among low/medium-cardinality columns only: a determinant that is
    # nearly unique "determines" everything trivially and is never reported.
    eligible = [
        c
        for c in columns
        if c not in duplicates and card[c] <= max(2, rows // 2) and card[c] <= 5000
    ][:60]
    fds: list[tuple[str, str, int, int]] = []
    for a, b in permutations(eligible, 2):
        if not ctx.clock.ok("functional dependencies", 1):
            break
        both = (codes[a] >= 0) & (codes[b] >= 0)
        support = int(both.sum())
        if support < 20:
            continue
        pair = codes[a][both] * (card[b] + 1) + codes[b][both]
        pairs = len(np.unique(pair))
        da = len(np.unique(codes[a][both]))
        db = len(np.unique(codes[b][both]))
        if pairs != da or support / da < 2:
            continue  # a does not determine b, or too few rows per value to say so
        if da == db:
            if a < b:  # report each bijection once
                ctx.add(
                    id=f"encoding:{a}|{b}",
                    kind="equivalent_encoding",
                    title=f"{a} and {b} encode the same information",
                    columns=[a, b],
                    basis="record_verified",
                    severity="low",
                    confidence="medium",
                    evidence=[
                        Evidence(label="distinct values (each)", value=da),
                        Evidence(label="rows compared", value=support),
                    ],
                    coverage=ctx.sample_coverage(),
                    limitations=[
                        *ctx.sample_limits(),
                        "One-to-one in the analysed rows; may be a code and its label.",
                    ],
                    suggested_action="Keep both for reporting (code + label); one is redundant "
                    "as a feature.",
                )
        elif db >= 2:
            fds.append((a, b, da, db))
    ctx.fds = fds


def _report_fds(ctx: _Ctx, composites: set[str]) -> None:
    reported = 0
    for a, b, da, db in sorted(ctx.fds, key=lambda f: (f[2], f[0], f[1])):
        if a in composites or reported >= 15:
            continue  # a composite determines its parts by construction
        reported += 1
        ctx.add(
            id=f"fd:{a}->{b}",
            kind="functional_dependency",
            title=f"Each {a} value maps to exactly one {b} value",
            columns=[b],
            related=[a],
            basis="record_verified",
            severity="info",
            confidence="medium" if ctx.sample.method == "all_rows" else "low",
            evidence=[
                Evidence(label=f"distinct {a}", value=da),
                Evidence(label=f"distinct {b}", value=db),
            ],
            coverage=ctx.sample_coverage(),
            limitations=[
                *ctx.sample_limits(),
                "Observed dependency, not a proven business rule; new data may break it.",
            ],
            suggested_action=f"Informational: {b} looks like a hierarchy level above {a}.",
        )


# --------------------------------------------------------------------------------------------
# Phase D: derived / composite columns
# --------------------------------------------------------------------------------------------


def _segment(value: str, parts: Sequence[str]) -> list[str] | None:
    """Separators that rebuild ``value`` from ``parts`` in order, or None."""
    if not value.startswith(parts[0]):
        return None
    pos = len(parts[0])
    seps: list[str] = []
    for part in parts[1:]:
        idx = value.find(part, pos)
        if idx < 0:
            return None
        seps.append(value[pos:idx])
        pos = idx + len(part)
    return seps if pos == len(value) else None


def _composite_phase(ctx: _Ctx) -> set[str]:
    found: set[str] = set()
    names = {n.lower(): n for n in ctx.types}
    strings = [n for n, t in ctx.types.items() if t == "string" and ctx.sample_distinct(n) >= 2]
    pool = [n for n in ctx.types if ctx.sample_distinct(n) >= 2]
    for target in strings[:40]:
        if not ctx.clock.ok("composite columns", len(pool)):
            break
        t_present = ctx.present[target]
        probe_idx = np.flatnonzero(t_present)[:200]
        t_vals = ctx.raw[target][probe_idx].tolist()
        t_distinct = ctx.sample_distinct(target)
        hits: list[tuple[str, float]] = []
        for part in pool:
            if part == target or ctx.sample_distinct(part) > t_distinct:
                continue
            p_vals = ctx.stripped[part][probe_idx].tolist()
            pairs = [(p, t) for p, t in zip(p_vals, t_vals, strict=True) if p]
            if len(pairs) < 10:
                continue
            contained = sum(1 for p, t in pairs if p in t) / len(pairs)
            if contained >= 0.98:
                position = float(np.median([t.find(p) for p, t in pairs]))
                hits.append((part, position))
        verified = None
        if len(hits) >= 2:
            ordered = [h for h, _ in sorted(hits, key=lambda h: (h[1], h[0]))][:4]
            for size in (2, 3):
                for combo in combinations(ordered, size):
                    if not ctx.clock.ok("composite columns", 1):
                        break
                    verified = _verify_composite(ctx, target, list(combo))
                    if verified is not None:
                        break
                if verified is not None:
                    break
        if verified is not None:
            found.add(target)
            ctx.findings.append(verified)
            continue
        named = _named_parts(target, names)
        if named:
            ctx.add(
                id=f"composite_unconfirmed:{target}",
                kind="composite_name_unconfirmed",
                title=f"{target} is named like a combination of {' and '.join(named)}, but the "
                "records do not confirm it",
                columns=[target],
                related=named,
                basis="record_verified",
                severity="info",
                confidence="medium",
                evidence=[Evidence(label="rows rebuilt exactly from the named columns", value=0)],
                coverage=ctx.sample_coverage(),
                limitations=ctx.sample_limits(),
                suggested_action="Not treated as redundant: its values carry information the named "
                "columns do not.",
            )
    return found


def _named_parts(target: str, names: dict[str, str]) -> list[str]:
    parts = re.split(r"_and_|_&_| and |_by_|_x_|_with_", target, flags=re.I)
    if len(parts) >= 2 and all(p.lower() in names for p in parts):
        return [names[p.lower()] for p in parts]
    return []


def _verify_composite(ctx: _Ctx, target: str, parts: list[str]) -> DataFinding | None:
    probe = np.flatnonzero(
        ctx.present[target] & np.logical_and.reduce([ctx.present[p] for p in parts])
    )
    if probe.size < 20:
        return None
    for trimmed in (False, True):
        source = ctx.stripped if trimmed else ctx.raw
        t_src = ctx.stripped[target] if trimmed else ctx.raw[target]
        seps_seen: Counter[tuple[str, ...]] = Counter()
        for i in probe[:200].tolist():
            found = _segment(str(t_src[i]), [str(source[p][i]) for p in parts])
            if found is not None:
                seps_seen[tuple(found)] += 1
        if not seps_seen:
            continue
        seps, count = seps_seen.most_common(1)[0]
        if count < 0.98 * min(200, probe.size) or not all(_SEPARATOR.match(s) for s in seps):
            continue
        rebuilt = source[parts[0]][probe].astype(object)
        for sep, part in zip(seps, parts[1:], strict=True):
            rebuilt = rebuilt + sep + source[part][probe].astype(object)
        matches = int(np.sum(rebuilt == t_src[probe]))
        comparable = int(probe.size)
        if matches / comparable < 0.995:
            continue
        rows = ctx.sample.rows
        incomplete_rows = rows - comparable
        ambiguous = any(
            sep == "" or any(sep in str(v) for v in source[p][probe].tolist())
            for sep in seps
            for p in parts
        )
        exact = matches == comparable
        limitations = [*ctx.sample_limits()]
        if not exact:
            limitations.append(f"{comparable - matches} analysed row(s) do not follow the pattern.")
        if trimmed:
            limitations.append("Matches after trimming surrounding whitespace.")
        if ambiguous:
            limitations.append(
                "The separator also occurs inside part values (or is empty), so values cannot "
                "always be split back; deriving it from the parts is still exact."
            )
        if incomplete_rows:
            limitations.append(f"{incomplete_rows} row(s) with a missing value were not compared.")
        confidence: Level = "high" if exact and ctx.sample.method == "all_rows" else "medium"
        joined = " + ".join(f"{p}" for p in parts)
        return DataFinding(
            id=f"derived:{target}",
            kind="derived_composite",
            title=f"{target} is derivable from {' and '.join(parts)}",
            columns=[target],
            related=list(parts),
            basis="record_verified",
            severity="medium",
            confidence=confidence,
            evidence=[
                Evidence(
                    label="pattern", value=joined + (f" (separator {seps[0]!r})" if seps else "")
                ),
                Evidence(label="rows rebuilt exactly", value=matches),
                Evidence(label="rows compared", value=comparable),
                Evidence(label="rows not compared (missing values)", value=incomplete_rows),
            ],
            coverage=ctx.sample_coverage(),
            limitations=limitations,
            suggested_action=f"Drop {target}; it can be rebuilt from {', '.join(parts)}.",
            details={
                "parts": parts,
                "separators": list(seps),
                "trimmed": trimmed,
                "match_rows": matches,
                "compared_rows": comparable,
                "ambiguous": ambiguous,
            },
        )
    return None


# --------------------------------------------------------------------------------------------
# Phase E: numeric associations and arithmetic relationships
# --------------------------------------------------------------------------------------------


def _numeric_phase(ctx: _Ctx) -> None:
    numeric = [
        c
        for c, arr in ctx.numeric.items()
        if np.isfinite(arr).sum() >= 30
        and float(np.nanstd(arr)) > 0
        and ctx.semantic.get(c, ("measure", ""))[0] not in {"identifier", "code"}
    ]
    if len(numeric) > 40:
        ctx.clock.incomplete.append("correlation: only the first 40 numeric columns analysed")
        numeric = numeric[:40]
    for a, b in combinations(numeric, 2):
        if not ctx.clock.ok("correlation", 1):
            break
        x, y = ctx.numeric[a], ctx.numeric[b]
        mask = np.isfinite(x) & np.isfinite(y)
        if mask.sum() < 30:
            continue
        r = float(np.corrcoef(x[mask], y[mask])[0, 1])
        if math.isfinite(r) and abs(r) >= 0.9:
            ctx.add(
                id=f"corr:{a}|{b}",
                kind="high_correlation",
                title=f"{a} and {b} are strongly correlated (r = {r:.2f})",
                columns=[a, b],
                basis="statistical",
                severity="info",
                confidence="medium",
                evidence=[
                    Evidence(label="Pearson r", value=round(r, 4)),
                    Evidence(label="rows compared", value=int(mask.sum())),
                ],
                coverage=ctx.sample_coverage(),
                limitations=[
                    *ctx.sample_limits(),
                    "Association only: both columns can be independently meaningful.",
                ],
                suggested_action="Informational; never removed automatically.",
                details={"r": round(r, 4)},
            )
    _arithmetic(ctx, numeric[:20])


_OPS = {
    "+": lambda a, b: a + b,
    "*": lambda a, b: a * b,
    "-": lambda a, b: a - b,
    "/": lambda a, b: np.divide(a, b, out=np.full_like(a, np.nan), where=b != 0),
}


def _arithmetic(ctx: _Ctx, numeric: list[str]) -> None:
    limit = 10_000  # rows used for arithmetic checks
    arrays = {c: ctx.numeric[c][:limit] for c in numeric}
    found: set[frozenset[str]] = set()  # one relation per column triple (C = A*B == A = C/B)
    passes = ((("+", 0), ("*", 0)), (("-", 0), ("-", 1), ("/", 0), ("/", 1)))
    for forms in passes:  # sums/products first, so "C = A * B" wins over "A = C / B"
        for target in numeric:
            for a, b in combinations([c for c in numeric if c != target], 2):
                if frozenset((target, a, b)) in found:
                    continue
                if not ctx.clock.ok("arithmetic relationships", len(forms)):
                    return
                if _relation(ctx, arrays, target, a, b, forms, limit):
                    found.add(frozenset((target, a, b)))


def _relation(
    ctx: _Ctx,
    arrays: dict[str, np.ndarray[Any, Any]],
    target: str,
    a: str,
    b: str,
    forms: tuple[tuple[str, int], ...],
    limit: int,
) -> bool:
    t, x, y = arrays[target], arrays[a], arrays[b]
    mask = np.isfinite(t) & np.isfinite(x) & np.isfinite(y)
    n = int(mask.sum())
    if n < 30:
        return False
    for symbol, swap in forms:
        lhs, rhs = (b, a) if swap else (a, b)
        value = _OPS[symbol](arrays[lhs][mask], arrays[rhs][mask])
        close = np.isclose(t[mask], value, rtol=1e-6, atol=0.0051)
        rate = float(np.mean(close))
        if rate >= 0.99 and not np.allclose(t[mask], arrays[lhs][mask]):
            ctx.add(
                id=f"arith:{target}={lhs}{symbol}{rhs}",
                kind="arithmetic_relationship",
                title=f"{target} ≈ {lhs} {symbol} {rhs}",
                columns=[target],
                related=[lhs, rhs],
                basis="record_verified",
                severity="low",
                confidence="medium" if rate < 1 or ctx.sample.method != "all_rows" else "high",
                evidence=[
                    Evidence(label="rows matching (within 0.005)", value=int(close.sum())),
                    Evidence(label="rows compared", value=n),
                ],
                coverage=Coverage(
                    method="systematic_sample"
                    if ctx.sample.rows > limit or ctx.sample.method != "all_rows"
                    else "all_rows",
                    rows_total=ctx.stats.row_count,
                    rows_analyzed=min(ctx.sample.rows, limit),
                    sampled=ctx.sample.rows > limit or ctx.sample.method != "all_rows",
                ),
                limitations=[
                    *ctx.sample_limits(),
                    "Only pairwise +, -, *, / relations are checked.",
                ],
                suggested_action="Candidate consistency rule; a cross-column check is not "
                "an allowlisted operation yet.",
                details={"expression": [lhs, symbol, rhs], "match_rate": round(rate, 4)},
            )
            return True
    return False


# --------------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------------


def analyze_records(
    sample: Sample,
    stats: FullStats,
    budget: Budget,
    *,
    source_name: str,
    schema_fingerprint: str,
    dataset_checksum: str | None,
) -> IntelligenceReport:
    clock = _Clock(budget)
    columns = sample.columns
    incomplete: list[str] = []
    if len(columns) > budget.max_columns:
        incomplete.append(f"only the first {budget.max_columns} of {len(columns)} columns analysed")
        columns = columns[: budget.max_columns]
        sample = Sample(
            columns,
            {c: sample.values[c] for c, _, _ in columns},
            sample.rows,
            sample.method,
            sample.description,
        )
    if sample.method == "partial_scan":
        incomplete.append(f"rows: {sample.description}")
    ctx = _Ctx(sample, stats, clock)
    composites: set[str] = set()
    if sample.rows:
        _column_phase(ctx)
        _row_phase(ctx)
        _relationship_phase(ctx)
        composites = _composite_phase(ctx)
        _report_fds(ctx, composites)
        _numeric_phase(ctx)
    findings = ctx.findings
    if len(findings) > budget.max_findings:
        incomplete.append(f"only the first {budget.max_findings} findings kept")
        findings = findings[: budget.max_findings]
    nulls = [stats.null_pct.get(c) for c, _, _ in columns]
    completeness = (
        round(100 - sum(n for n in nulls if n is not None) / len(nulls), 2)
        if nulls and all(n is not None for n in nulls)
        else None
    )
    profiles = [
        ColumnProfile(
            name=c,
            type=t,
            semantic=ctx.semantic.get(c, (None, None))[0],
            semantic_basis=ctx.semantic.get(c, (None, None))[1],
            null_pct=stats.null_pct.get(c),
            distinct=stats.distinct.get(c),
        )
        for c, t, _ in columns
    ]
    return IntelligenceReport(
        source_kind="dataset",
        source_name=source_name,
        schema_fingerprint=schema_fingerprint,
        dataset_checksum=dataset_checksum,
        budget_key=budget.key(),
        rows_total=stats.row_count,
        rows_analyzed=sample.rows,
        sampled=sample.method != "all_rows",
        sampling=sample.description,
        complete=not (incomplete or clock.incomplete),
        incomplete=[*incomplete, *clock.incomplete],
        budget=asdict(budget),
        resources={"duration_ms": clock.elapsed_ms(), "candidate_checks": clock.checks},
        completeness_pct=completeness,
        columns=profiles,
        findings=findings,
    )


def severity_rank(severity: Severity) -> int:
    return {"high": 0, "medium": 1, "low": 2, "info": 3}[severity]
