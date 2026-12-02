"""Independent reference interpreter for PipelineSpec semantics (M5 synthetic testing).

Written separately from the compiled runtimes (it imports nothing from ``app.compiler``): it
implements docs/compiler.md directly on Python values so that generated code is checked against
an independent oracle, not against itself. Deliberately limited to the canonical value forms the
synthetic generator emits (the empty field is the only null token); anything it cannot model
raises ``OracleUnsupported`` and the corresponding check is reported as not verifiable.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

from app.pipelines.spec import PipelineSpec

WS = " \t\n\r"
_INT = re.compile(r"[+-]?\d+")
_NUM = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d{1,4})?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TS = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?")


class OracleUnsupported(Exception):
    pass


class Invalid(Exception):
    pass


def parse(text: str, type_: str) -> Any:
    if type_ == "string":
        return text
    s = text.strip(WS)
    try:
        if type_ == "integer" and _INT.fullmatch(s):
            v = int(s)
            if -(2**63) <= v < 2**63:
                return v
        elif type_ == "decimal" and _NUM.fullmatch(s):
            return Decimal(s)
        elif type_ == "float" and _NUM.fullmatch(s):
            f = float(s)
            if math.isfinite(f) and (f == 0 or abs(f) >= 2.2250738585072014e-308):
                return f
        elif type_ == "boolean" and s in {"true", "True", "TRUE", "false", "False", "FALSE"}:
            return s.lower() == "true"
        elif type_ == "date" and _DATE.fullmatch(s):
            d = dt.date.fromisoformat(s)
            return d
        elif type_ == "timestamp" and _TS.fullmatch(s):
            return dt.datetime.fromisoformat(s.replace("T", " "))
    except (ValueError, InvalidOperation, OverflowError):
        pass
    raise Invalid


def cast(value: Any, source: str, target: str) -> Any:
    if value is None or source == target:
        return value
    if source == "string":
        return parse(value, target)
    pair = (source, target)
    if pair == ("integer", "string"):
        return str(value)
    if pair == ("boolean", "string"):
        return "true" if value else "false"
    if pair == ("date", "string"):
        return value.isoformat()
    if pair == ("boolean", "integer"):
        return int(value)
    if pair == ("integer", "boolean"):
        if value in (0, 1):
            return bool(value)
        raise Invalid
    if target == "integer" and source in {"float", "decimal"}:
        if value != int(value):
            raise Invalid
        return int(value)
    if pair in {("integer", "float"), ("decimal", "float")}:
        return float(value)
    if pair == ("integer", "decimal"):
        return Decimal(value)
    if pair == ("date", "timestamp"):
        return dt.datetime(value.year, value.month, value.day)
    if pair == ("timestamp", "date"):
        return value.date()
    raise OracleUnsupported(f"cast {source} -> {target}")


def literal(value: Any, type_: str) -> Any:
    if value is None:
        return None
    if type_ == "date":
        return dt.date.fromisoformat(str(value))
    if type_ == "timestamp":
        return dt.datetime.fromisoformat(str(value).replace("T", " "))
    if type_ == "decimal":
        return Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value))
    if type_ == "float" and not isinstance(value, bool):
        return float(value)
    return value


def _cmp(op: str, a: Any, b: Any) -> bool:
    if op == "is_null":
        return a is None
    if op == "not_null":
        return a is not None
    if a is None:
        return False
    checks: dict[str, Any] = {
        "eq": lambda: a == b,
        "ne": lambda: a != b,
        "gt": lambda: a > b,
        "gte": lambda: a >= b,
        "lt": lambda: a < b,
        "lte": lambda: a <= b,
        "in": lambda: a in b,
        "not_in": lambda: a not in b,
    }
    return bool(checks[op]())


class Result:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.columns: list[str] = []
        self.types: dict[str, str] = {}
        self.rejected: dict[int, str] = {}  # input row -> step id
        self.failure: str | None = None  # failing step id
        self.status = "succeeded"
        self.warnings: list[str] = []
        self.filtered = 0
        self.deduplicated = 0
        self.read = 0


def run(spec: PipelineSpec, header: list[str], records: list[list[str]]) -> Result:
    out = Result()
    types: dict[str, str] = {c.name: c.type for c in spec.schema_.columns}
    if header != [c.name for c in spec.schema_.columns]:
        raise OracleUnsupported("header differs from the schema")
    rows: list[dict[str, Any]] = []
    for i, fields in enumerate(records, start=1):
        out.read += 1
        row: dict[str, Any] = {"#": i}
        bad = False
        for name, text in zip(header, fields, strict=True):
            if text == "":
                row[name] = None
                continue
            try:
                row[name] = parse(text, types[name])
            except Invalid:
                bad = True
        if bad:
            out.rejected[i] = "input"
        else:
            rows.append(row)

    def reject(step: Any, violating: list[bool]) -> list[dict[str, Any]]:
        nonlocal rows
        if any(violating) and getattr(step.params, "on_failure", "reject_row") == "fail_pipeline":
            out.failure = step.id
            raise _Stop
        for r, v in zip(rows, violating, strict=True):
            if v:
                out.rejected[r["#"]] = step.id
        return [r for r, v in zip(rows, violating, strict=True) if not v]

    try:
        for step in spec.steps:
            p: Any = step.params
            op = step.op
            if op == "select_columns":
                rows = [{"#": r["#"], **{c: r[c] for c in p.columns}} for r in rows]
                types = {c: types[c] for c in p.columns}
            elif op == "rename_columns":
                rows = [{p.mapping.get(k, k): v for k, v in r.items()} for r in rows]
                types = {p.mapping.get(k, k): t for k, t in types.items()}
            elif op == "remove_duplicates":
                keys = list(p.subset) if p.subset else list(types)
                seen: set[tuple[Any, ...]] = set()
                ordered = rows if p.keep == "first" else list(reversed(rows))
                kept = []
                for r in ordered:
                    k = tuple(r[c] for c in keys)
                    if k not in seen:
                        seen.add(k)
                        kept.append(r)
                kept.sort(key=lambda r: r["#"])
                out.deduplicated += len(rows) - len(kept)
                rows = kept
            elif op == "handle_missing":
                if p.strategy == "drop_row":
                    kept = [r for r in rows if all(r[c] is not None for c in p.columns)]
                    out.filtered += len(rows) - len(kept)
                    rows = kept
                else:
                    for c in p.columns:
                        present = [r[c] for r in rows if r[c] is not None]
                        if p.strategy == "fill_constant":
                            fill = literal(p.value, types[c])
                        elif not present:
                            continue
                        elif p.strategy == "fill_mean":
                            fill = math.fsum(present) / len(present)
                        elif p.strategy == "fill_median":
                            s = sorted(present)
                            n = len(s)
                            fill = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
                        else:
                            counts = Counter(present)
                            top = max(counts.values())
                            fill = min(v for v, k in counts.items() if k == top)
                        for r in rows:
                            if r[c] is None:
                                r[c] = fill
            elif op == "cast_types":
                failed: list[bool] = []
                for r in rows:
                    bad = False
                    for c, target in p.casts.items():
                        try:
                            r[c] = cast(r[c], types[c], target)
                        except Invalid:
                            if p.on_error == "set_null":
                                r[c] = None
                            else:
                                bad = True
                    failed.append(bad)
                for c, target in p.casts.items():
                    types[c] = target
                if any(failed) and p.on_error == "fail_pipeline":
                    out.failure = step.id
                    raise _Stop
                rows = reject(step, failed)
            elif op == "trim_whitespace":
                for r in rows:
                    for c in p.columns:
                        if r[c] is not None:
                            r[c] = r[c].strip(WS)
            elif op == "filter_rows":
                kept = [r for r in rows if _passes(r, p, types)]
                out.filtered += len(rows) - len(kept)
                rows = kept
            elif op == "validate_not_null":
                rows = reject(step, [any(r[c] is None for c in p.columns) for r in rows])
            elif op == "validate_range":
                t = types[p.column]
                bounds = (literal(p.min, t), literal(p.max, t), bool(p.inclusive))
                rows = reject(step, [_out_of_range(r[p.column], *bounds) for r in rows])
            elif op == "validate_unique":
                keys = [tuple(r[c] for c in p.columns) for r in rows]
                counts = Counter(k for k in keys if None not in k)
                rows = reject(step, [None not in k and counts[k] > 1 for k in keys])
            elif op == "validate_allowed_values":
                t = types[p.column]
                allowed = {literal(v, t) for v in p.values}
                rows = reject(
                    step, [r[p.column] is not None and r[p.column] not in allowed for r in rows]
                )
            else:  # pragma: no cover - closed union
                raise OracleUnsupported(op)
    except _Stop:
        return out
    out.columns = list(types)
    out.types = dict(types)
    out.rows = rows
    _policy(spec, out)
    return out


class _Stop(Exception):
    pass


def _passes(r: dict[str, Any], p: Any, types: dict[str, str]) -> bool:
    results = (
        _cmp(
            c.operator,
            r[c.column],
            [literal(v, types[c.column]) for v in c.value]
            if isinstance(c.value, list)
            else literal(c.value, types[c.column]),
        )
        for c in p.conditions
    )
    return all(results) if p.combine == "and" else any(results)


def _out_of_range(v: Any, lo: Any, hi: Any, inclusive: bool) -> bool:
    if v is None:
        return False
    if lo is not None and (v < lo if inclusive else v <= lo):
        return True
    return hi is not None and (v > hi if inclusive else v >= hi)


def _policy(spec: PipelineSpec, out: Result) -> None:
    q = spec.quality
    n, total = len(out.rejected), out.read
    mode = getattr(q, "failure_policy", None)
    if mode is None:  # spec 1.0
        if total and n / total > q.max_rejected_ratio:  # type: ignore[union-attr]
            out.failure = "quality"
    elif mode == "strict":
        if n:
            out.failure = "quality"
    elif mode in {"reject_and_warn", "reject_and_fail_above_threshold"}:
        pct = Decimal(repr(float(q.rejection_threshold_percent or 0)))  # type: ignore[union-attr]
        if Decimal(n) * 100 > Decimal(total) * pct:
            if mode == "reject_and_fail_above_threshold":
                out.failure = "quality"
            else:
                out.warnings.append("rejection_threshold_exceeded")
    if out.failure:
        out.rows = []
        return
    if total == 0:
        out.warnings.append("empty_input")
    elif n == total:
        out.warnings.append("all_rows_rejected")
    elif not out.rows:
        out.warnings.append("empty_output")
    out.status = "succeeded_with_warnings" if out.warnings else "succeeded"
