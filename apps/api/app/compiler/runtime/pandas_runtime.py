"""DataPilot portable pipeline runtime for Python/pandas (compiler target "pandas").

This file is copied verbatim into every compiled pandas package as ``datapilot_runtime.py``; the
generated ``pipeline.py`` only calls these functions with literal arguments. It depends on the
Python standard library and pandas only, never contacts DataPilot, and reads no credentials
except an optional destination URL from the environment.

Normative semantics (docs/compiler.md, identical in every executable target):

* Input: CSV with the declared columns. The tokens in NULL_TOKENS (pandas' default NA set, the
  same set M1 profiling used) are null. Values are parsed strictly per declared type after
  trimming ASCII whitespace; a row with an unparseable value is rejected at step ``input``.
  A wrong number of fields, or a header that does not match the declared names, fails the run.
* Values are plain Python objects: int (64-bit range), float (finite IEEE double), Decimal, bool,
  datetime.date, datetime.datetime (naive, microseconds), str, None for null.
* Comparisons with null are false (rows with null never pass a filter condition other than
  is_null, and never violate range / allowed-values checks). Strings compare by code point.
* Rejected rows carry the 1-based input row number, step id, affected column, reason, the record
  at that step and the original input record (raw text). A record is rejected at most once: it
  leaves the flow at the first step that rejects it.
* The pipeline-level failure policy (``apply_failure_policy``) is evaluated after every step and
  before any output is written. Thresholds use integer basis points: exceeded when
  ``rejected * 10000 > rows_read * basis_points``. Filtering and deduplication are counted
  separately and never count as rejections.
* No partial output: outputs are written only after every step and the failure policy passed.
"""

from __future__ import annotations

import csv
import datetime as dt
import decimal
import json
import math
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import pandas as pd

RUNTIME_VERSION = "1.2.1"
ROW = "_dp_row"
NULL_TOKENS = frozenset(
    {
        "",
        "#N/A",
        "#N/A N/A",
        "#NA",
        "-1.#IND",
        "-1.#QNAN",
        "-NaN",
        "-nan",
        "1.#IND",
        "1.#QNAN",
        "<NA>",
        "N/A",
        "NA",
        "NULL",
        "NaN",
        "None",
        "n/a",
        "nan",
        "null",
    }
)
TRUE_TOKENS = frozenset({"true", "True", "TRUE"})
FALSE_TOKENS = frozenset({"false", "False", "FALSE"})
WS = " \t\n\r"
INT_RE = re.compile(r"[+-]?[0-9]+")
FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?")
DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
TS_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[ T]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,6}))?"
)
INT_MIN, INT_MAX = -(2**63), 2**63 - 1
FLOAT_MAX = 1.7976931348623157e308
FLOAT_MIN_NORMAL = 2.2250738585072014e-308


class PipelineFailure(Exception):
    """A fail_pipeline policy, the failure policy or malformed input stopped the run.
    ``details`` holds counts only (never record values)."""

    def __init__(self, step: str, reason: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason
        self.details = details or {}


class _Invalid(Exception):
    pass


# --------------------------------------------------------------------------- parsing


def parse_value(text: str, type_: str) -> Any:
    """Strictly parse trimmed text as ``type_``; raises _Invalid."""
    s = text.strip(WS)
    if type_ == "string":
        return text
    if type_ == "integer":
        if not INT_RE.fullmatch(s):
            raise _Invalid
        value = int(s)
        if not INT_MIN <= value <= INT_MAX:
            raise _Invalid
        return value
    if type_ == "float":
        if not FLOAT_RE.fullmatch(s):
            raise _Invalid
        return _finite(decimal.Decimal(s))
    if type_ == "decimal":
        if not FLOAT_RE.fullmatch(s):
            raise _Invalid
        return decimal.Decimal(s)
    if type_ == "boolean":
        if s in TRUE_TOKENS:
            return True
        if s in FALSE_TOKENS:
            return False
        raise _Invalid
    if type_ == "date":
        m = DATE_RE.fullmatch(s)
        if not m:
            raise _Invalid
        return _date(*m.groups())
    if type_ == "timestamp":
        m = TS_RE.fullmatch(s)
        if not m:
            raise _Invalid
        y, mo, d, h, mi, sec, frac = m.groups()
        day = _date(y, mo, d)
        if int(h) > 23 or int(mi) > 59 or int(sec) > 59:
            raise _Invalid
        micro = int((frac or "0").ljust(6, "0"))
        return dt.datetime(day.year, day.month, day.day, int(h), int(mi), int(sec), micro)
    raise _Invalid


def _date(y: str, m: str, d: str) -> dt.date:
    if int(y) < 1:
        raise _Invalid
    try:
        return dt.date(int(y), int(m), int(d))
    except ValueError as exc:
        raise _Invalid from exc


def _finite(value: decimal.Decimal) -> float:
    """Decimal -> float; values outside the normal double range (other than 0) are invalid."""
    if value != 0 and not FLOAT_MIN_NORMAL <= abs(value) <= decimal.Decimal(FLOAT_MAX):
        raise _Invalid
    return float(value)


def cast_value(value: Any, source: str, target: str) -> Any:
    """Typed value -> target type. Null stays null. Raises _Invalid when not representable."""
    if value is None or source == target:
        return value
    if target == "string":
        if source == "integer":
            return str(value)
        if source == "boolean":
            return "true" if value else "false"
        if source == "date":
            return value.isoformat()
        raise _Invalid  # float/decimal/timestamp -> string are rejected at compile time
    if source == "string":
        return parse_value(value, target)
    if source == "boolean" and target == "integer":
        return 1 if value else 0
    if source == "integer" and target == "boolean":
        if value in (0, 1):
            return value == 1
        raise _Invalid
    if target == "integer":  # from float / decimal: integral values only
        if isinstance(value, float) and not value.is_integer():
            raise _Invalid
        if isinstance(value, decimal.Decimal) and value != value.to_integral_value():
            raise _Invalid
        result = int(value)
        if not INT_MIN <= result <= INT_MAX:
            raise _Invalid
        return result
    if target == "float":
        return float(value) if source == "integer" else _finite(value)
    if target == "decimal":
        if source == "integer":
            return decimal.Decimal(value)
        raise _Invalid  # float -> decimal is rejected at compile time
    if source == "date" and target == "timestamp":
        return dt.datetime(value.year, value.month, value.day)
    if source == "timestamp" and target == "date":
        return value.date()
    raise _Invalid


def literal(value: Any, type_: str) -> Any:
    """A spec literal (JSON scalar) as a typed value for comparisons and fills."""
    if value is None:
        return None
    if type_ in {"date", "timestamp"} or (type_ == "decimal" and isinstance(value, str)):
        return parse_value(str(value), type_)
    if type_ == "decimal":
        return decimal.Decimal(repr(value)) if isinstance(value, float) else decimal.Decimal(value)
    if type_ == "float":
        return float(value)
    return value


# --------------------------------------------------------------------------- I/O


class Rejected:
    """Rejected records: (input_row, step_id, affected_column, reason, record at that step)."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, str, str, str, dict[str, Any]]] = []

    def add(
        self,
        frame: pd.DataFrame,
        mask: Sequence[bool],
        step: str,
        reason: str,
        column: str | Sequence[str],
    ) -> None:
        columns = [c for c in frame.columns if c != ROW]
        per_row = not isinstance(column, str)
        for i, (keep, (_, record)) in enumerate(zip(mask, frame.iterrows(), strict=True)):
            if keep:
                affected = column[i] if per_row else column
                data = {c: record[c] for c in columns}
                self.rows.append((int(record[ROW]), step, str(affected), reason, data))

    def __len__(self) -> int:
        return len(self.rows)

    def breakdown(self) -> dict[str, dict[str, int]]:
        """Rejected-record counts by step and reason (no values)."""
        out: dict[str, dict[str, int]] = {}
        for _, step, _, reason, _ in self.rows:
            out.setdefault(step, {}).setdefault(reason, 0)
            out[step][reason] += 1
        return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def read_input(
    path: str,
    schema: Sequence[tuple[str, str]],
    *,
    delimiter: str,
    header: bool,
    encoding: str,
    rejected: Rejected,
) -> tuple[pd.DataFrame, int]:
    names = [n for n, _ in schema]
    records: list[dict[str, Any]] = []
    total = 0
    with open(path, newline="", encoding=encoding) as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        if header:
            first = next(reader, None)
            if first != names:
                raise PipelineFailure("input", "header does not match the declared columns")
        for line_number, fields in enumerate(reader, start=1):
            if not fields and len(names) == 1:
                fields = [""]  # a blank line in a one-column file is a null value (as in COPY)
            if len(fields) != len(names):
                raise PipelineFailure("input", f"row {line_number} has {len(fields)} fields")
            total += 1
            record: dict[str, Any] = {ROW: line_number}
            raw: dict[str, Any] = {}
            bad: tuple[str, str] | None = None
            for (name, type_), text in zip(schema, fields, strict=True):
                if text in NULL_TOKENS:
                    record[name] = raw[name] = None
                    continue
                raw[name] = text
                try:
                    record[name] = parse_value(text, type_)
                except _Invalid:
                    bad = bad or (name, f"invalid {type_} in column {name}")
            if bad:
                rejected.rows.append((line_number, "input", bad[0], bad[1], raw))
            else:
                records.append(record)
    frame = pd.DataFrame(records, columns=[ROW, *names], dtype=object)
    return frame, total


def format_value(value: Any) -> str:
    """Canonical text: ISO dates, 'YYYY-MM-DD HH:MM:SS[.f]' timestamps (trailing fractional
    zeros dropped, as PostgreSQL prints them), plain-notation decimals, true/false."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, dt.datetime):
        text = value.strftime("%Y-%m-%d %H:%M:%S")
        if value.microsecond:
            text += f".{value.microsecond:06d}".rstrip("0")
        return text
    if isinstance(value, decimal.Decimal):
        return format(value.copy_abs() if value == 0 else value, "f")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | str | float):
        return value
    return format_value(value)


def write_csv(path: str, columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    tmp = f"{path}.partial"
    with open(tmp, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow([format_value(v) for v in row])
    os.replace(tmp, path)


def write_output(frame: pd.DataFrame, columns: Sequence[str], output_path: str) -> None:
    ordered = frame.sort_values(ROW, kind="stable")
    write_csv(output_path, columns, ordered[list(columns)].itertuples(index=False, name=None))


def original_records(
    path: str,
    schema: Sequence[tuple[str, str]],
    *,
    delimiter: str,
    header: bool,
    encoding: str,
    rows: set[int],
) -> dict[int, dict[str, str | None]]:
    """The raw input text of the given 1-based data rows (empty fields as null), re-read from
    the input file so the run never holds a second copy of every record."""
    names = [n for n, _ in schema]
    found: dict[int, dict[str, str | None]] = {}
    if not rows:
        return found
    with open(path, newline="", encoding=encoding) as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        if header:
            next(reader, None)
        for line_number, fields in enumerate(reader, start=1):
            if line_number in rows:
                if not fields and len(names) == 1:
                    fields = [""]
                found[line_number] = {
                    n: (v if v != "" else None) for n, v in zip(names, fields, strict=False)
                }
    return found


def write_rejected(
    rejected: Rejected,
    rejected_path: str,
    originals: dict[int, dict[str, str | None]] | None = None,
) -> None:
    rows = sorted(rejected.rows, key=lambda r: r[0])
    known = originals or {}
    write_csv(
        rejected_path,
        ["input_row", "step_id", "affected_column", "reason", "record", "original_record"],
        (
            (
                r[0],
                r[1],
                r[2],
                r[3],
                json.dumps({k: _json_value(v) for k, v in r[4].items()}, sort_keys=True),
                json.dumps(known.get(r[0], {}), sort_keys=True),
            )
            for r in rows
        ),
    )


def write_postgres(
    frame: pd.DataFrame,
    columns: Sequence[str],
    types: Sequence[str],
    *,
    connection_env: str,
    schema: str,
    table: str,
    mode: str,
) -> None:
    """Transactional write to a registered Postgres destination (URL from the environment)."""
    import sqlalchemy as sa  # optional dependency, only for postgres destinations

    url = os.environ.get(connection_env)
    if not url:
        raise PipelineFailure("output", f"set {connection_env} to the destination database URL")
    engine = sa.create_engine(url)
    sql_types: dict[str, Any] = {
        "string": sa.Text(),
        "integer": sa.BigInteger(),
        "float": sa.Float(precision=53),
        "decimal": sa.Numeric(),
        "boolean": sa.Boolean(),
        "date": sa.Date(),
        "timestamp": sa.DateTime(),
    }
    meta = sa.MetaData(schema=schema)
    target = sa.Table(
        table, meta, *[sa.Column(c, sql_types[t]) for c, t in zip(columns, types, strict=True)]
    )
    ordered = frame.sort_values(ROW, kind="stable")
    payload = [
        dict(zip(columns, row, strict=True))
        for row in ordered[list(columns)].itertuples(index=False, name=None)
    ]
    with engine.begin() as conn:
        exists = sa.inspect(conn).has_table(table, schema=schema)
        if mode == "fail_if_exists":
            if exists:
                raise PipelineFailure("output", f"{schema}.{table} already exists")
            meta.create_all(conn)
        elif not exists:
            raise PipelineFailure("output", f"{schema}.{table} does not exist")
        elif mode == "replace":
            conn.execute(target.delete())
        if payload:
            conn.execute(target.insert(), payload)


# --------------------------------------------------------------------------- steps


def _rows(frame: pd.DataFrame, keep: Sequence[bool]) -> pd.DataFrame:
    """Rows where ``keep`` is true, by position. (``frame[[]]`` would select zero *columns* on an
    empty frame, so a boolean list is never used as a column indexer.)"""
    return frame.iloc[[i for i, k in enumerate(keep) if k]]


def _mask(frame: pd.DataFrame, fn: Callable[[dict[str, Any]], bool]) -> list[bool]:
    records: list[dict[str, Any]] = frame.to_dict("records")  # type: ignore[assignment]
    return [bool(fn(record)) for record in records]


def _apply_failure(
    frame: pd.DataFrame,
    violation: list[bool],
    *,
    step: str,
    reason: str,
    column: str | Sequence[str],
    on_failure: str,
    rejected: Rejected,
) -> pd.DataFrame:
    if not any(violation):
        return frame
    if on_failure == "fail_pipeline":
        raise PipelineFailure(step, f"{sum(violation)} row(s): {reason}")
    rejected.add(frame, violation, step, reason, column)
    return _rows(frame, [not v for v in violation])


def select_columns(frame: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    return frame[[ROW, *columns]]


def rename_columns(frame: pd.DataFrame, mapping: dict[str, str]) -> pd.DataFrame:
    return frame.rename(columns=mapping)


def remove_duplicates(frame: pd.DataFrame, subset: Sequence[str] | None, keep: str) -> pd.DataFrame:
    keys = list(subset) if subset is not None else [c for c in frame.columns if c != ROW]
    ordered = frame.sort_values(ROW, kind="stable")
    seen: set[tuple[Any, ...]] = set()
    keep_rows: list[bool] = [False] * len(ordered)
    records = ordered[keys].itertuples(index=False, name=None)
    positions = range(len(ordered)) if keep == "first" else range(len(ordered) - 1, -1, -1)
    keyed = list(records)
    for i in positions:
        key = tuple(keyed[i])
        if key not in seen:
            seen.add(key)
            keep_rows[i] = True
    return _rows(ordered, keep_rows)


def drop_missing(frame: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    keep = _mask(frame, lambda r: all(r[c] is not None for c in columns))
    return _rows(frame, keep)


def fill_constant(
    frame: pd.DataFrame, columns: Sequence[str], values: dict[str, Any]
) -> pd.DataFrame:
    frame = frame.copy()
    for c in columns:
        frame[c] = pd.Series(
            [values[c] if v is None else v for v in frame[c]], index=frame.index, dtype=object
        )
    return frame


def fill_statistic(frame: pd.DataFrame, columns: Sequence[str], statistic: str) -> pd.DataFrame:
    frame = frame.copy()
    for c in columns:
        present = [v for v in frame[c] if v is not None]
        if not present:
            continue
        if statistic == "mean":
            fill: Any = math.fsum(present) / len(present)
        elif statistic == "median":
            ordered = sorted(present)
            mid = len(ordered) // 2
            fill = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
        else:  # mode: most frequent; ties -> smallest value
            counts = Counter(present)
            best = max(counts.values())
            fill = min(v for v, n in counts.items() if n == best)
        frame[c] = pd.Series(
            [fill if v is None else v for v in frame[c]], index=frame.index, dtype=object
        )
    return frame


def cast_types(
    frame: pd.DataFrame,
    casts: Sequence[tuple[str, str, str]],
    *,
    on_error: str,
    step: str,
    rejected: Rejected,
) -> pd.DataFrame:
    frame = frame.copy()
    failed = [False] * len(frame)
    first_reason: list[str | None] = [None] * len(frame)
    first_column: list[str] = [""] * len(frame)
    for column, source, target in casts:
        out: list[Any] = []
        for i, value in enumerate(frame[column]):
            try:
                out.append(cast_value(value, source, target))
            except _Invalid:
                if on_error == "set_null":
                    out.append(None)
                    continue
                failed[i] = True
                if first_reason[i] is None:
                    first_reason[i] = f"cannot cast {column} to {target}"
                    first_column[i] = column
                out.append(value)
        frame[column] = pd.Series(out, index=frame.index, dtype=object)
    if not any(failed):
        return frame
    if on_error == "fail_pipeline":
        raise PipelineFailure(step, f"{sum(failed)} row(s) could not be cast")
    for i, bad in enumerate(failed):
        if bad:
            rejected.add(
                frame.iloc[[i]], [True], step, first_reason[i] or "cast failed", first_column[i]
            )
    return _rows(frame, [not f for f in failed])


def trim_whitespace(frame: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    frame = frame.copy()
    for c in columns:
        frame[c] = pd.Series(
            [None if v is None else v.strip(WS) for v in frame[c]], index=frame.index, dtype=object
        )
    return frame


_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
}


def _condition(record: dict[str, Any], column: str, op: str, value: Any) -> bool:
    current = record[column]
    if op == "is_null":
        return current is None
    if op == "not_null":
        return current is not None
    if current is None:
        return False  # comparisons with null are false
    return _OPS[op](current, value)


def filter_rows(
    frame: pd.DataFrame, conditions: Sequence[tuple[str, str, Any]], combine: str
) -> pd.DataFrame:
    join = all if combine == "and" else any
    keep = _mask(frame, lambda r: join(_condition(r, c, op, v) for c, op, v in conditions))
    return _rows(frame, keep)


def validate_not_null(frame: pd.DataFrame, columns: Sequence[str], **kw: Any) -> pd.DataFrame:
    records: list[dict[str, Any]] = frame.to_dict("records")  # type: ignore[assignment]
    violation = [any(r[c] is None for c in columns) for r in records]
    first_null = [next((c for c in columns if r[c] is None), "") for r in records]
    return _apply_failure(
        frame, violation, reason=f"null in {', '.join(columns)}", column=first_null, **kw
    )


def validate_range(
    frame: pd.DataFrame, column: str, low: Any, high: Any, inclusive: bool, **kw: Any
) -> pd.DataFrame:
    def bad(r: dict[str, Any]) -> bool:
        v = r[column]
        if v is None:
            return False
        if low is not None and (v < low if inclusive else v <= low):
            return True
        return high is not None and (v > high if inclusive else v >= high)

    return _apply_failure(
        frame, _mask(frame, bad), reason=f"{column} out of range", column=column, **kw
    )


def validate_unique(frame: pd.DataFrame, columns: Sequence[str], **kw: Any) -> pd.DataFrame:
    keys = [tuple(r[c] for c in columns) for r in frame.to_dict("records")]
    counts = Counter(k for k in keys if all(v is not None for v in k))
    violation = [all(v is not None for v in k) and counts[k] > 1 for k in keys]
    return _apply_failure(
        frame,
        violation,
        reason=f"duplicate {', '.join(columns)}",
        column=", ".join(columns),
        **kw,
    )


def validate_allowed_values(
    frame: pd.DataFrame, column: str, values: Sequence[Any], **kw: Any
) -> pd.DataFrame:
    allowed = set(values)
    violation = _mask(frame, lambda r: r[column] is not None and r[column] not in allowed)
    return _apply_failure(frame, violation, reason=f"{column} not allowed", column=column, **kw)


def check_quality(total: int, rejected: Rejected, max_ratio: float) -> None:
    """Spec 1.0 (legacy) threshold, unchanged: fail above ``max_ratio`` of the input rows."""
    if total and len(rejected) / total > max_ratio:
        raise PipelineFailure(
            "quality", f"{len(rejected)} of {total} rows rejected (max ratio {max_ratio})"
        )


def data_warnings(rows_read: int, rows_rejected: int, rows_written: int) -> list[dict[str, Any]]:
    """Empty results are never reported as an ordinary successful cleaning run."""
    if rows_read == 0:
        return [{"code": "empty_input", "message": "The input contained no records."}]
    if rows_rejected == rows_read:
        return [{"code": "all_rows_rejected", "message": "Every input record was rejected."}]
    if rows_written == 0:
        return [
            {
                "code": "empty_output",
                "message": "No records remain after filtering and deduplication.",
            }
        ]
    return []


def apply_failure_policy(
    policy: dict[str, Any], total: int, rejected: Rejected, rows_written: int
) -> dict[str, Any]:
    """Evaluate the pipeline-level failure policy (docs/compiler.md). Raises PipelineFailure
    (step ``quality``) when the run must fail; otherwise returns the status and warnings."""
    count = len(rejected)
    details: dict[str, Any] = {
        "rows_read": total,
        "rows_rejected": count,
        "rejections": rejected.breakdown(),
    }
    mode = policy["mode"]
    warnings: list[dict[str, Any]] = []
    if mode == "legacy_max_ratio":
        try:
            check_quality(total, rejected, policy["max_ratio"])
        except PipelineFailure as exc:
            raise PipelineFailure(exc.step, exc.reason, details) from None
    elif mode == "strict":
        if count:
            raise PipelineFailure(
                "quality",
                f"strict validation: {count} of {total} rows violated a validation rule",
                details,
            )
    elif mode in ("reject_and_warn", "reject_and_fail_above_threshold"):
        bp = int(policy["threshold_basis_points"])
        limit = (total * bp) // 10000
        if count * 10000 > total * bp:
            pct = policy["threshold_percent"]
            if mode == "reject_and_fail_above_threshold":
                raise PipelineFailure(
                    "quality",
                    f"{count} of {total} rows rejected; the limit is {limit} ({pct}%)",
                    {**details, "limit_rows": limit, "threshold_percent": pct},
                )
            warnings.append(
                {
                    "code": "rejection_threshold_exceeded",
                    "message": f"{count} of {total} rows rejected, above the warning threshold "
                    f"of {pct}% ({limit} rows).",
                    "rows_rejected": count,
                    "limit_rows": limit,
                    "threshold_percent": pct,
                }
            )
    elif mode != "reject_and_continue":
        raise PipelineFailure("quality", f"unknown failure policy {mode}")
    warnings += data_warnings(total, count, rows_written)
    return {
        "status": "succeeded_with_warnings" if warnings else "succeeded",
        "failure_policy": mode,
        "warnings": warnings,
        "rejections": details["rejections"],
    }


def guard_review(review_required: bool) -> None:
    # No override: a review-required version is never execution-ready (resolve and recompile).
    if review_required:
        raise PipelineFailure(
            "review",
            "this plan version requires human review and is not approved for execution",
        )
