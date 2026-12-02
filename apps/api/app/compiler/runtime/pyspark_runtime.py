"""DataPilot portable pipeline runtime for PySpark >= 3.5 (compiler target "pyspark").

Copied verbatim into compiled PySpark packages as ``datapilot_spark_runtime.py``. Mirrors the
pandas runtime's semantics (docs/compiler.md) with DataFrame operations. COMPILE-ONLY: this
target is syntax- and structure-tested by DataPilot but has not been executed against Spark in
the verification environment; validate it on your cluster before production use.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql import types as T

RUNTIME_VERSION = "1.2.0"
ROW = "_dp_row"
NULL_TOKENS = [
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
]
WS = r"^[ \t\n\r]+|[ \t\n\r]+$"
INT_RE = r"^[+-]?[0-9]+$"
NUM_RE = r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]{1,4})?$"
DATE_RE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
TS_RE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?$"


class PipelineFailure(Exception):
    def __init__(self, step: str, reason: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason
        self.details = details or {}


def session() -> SparkSession:
    spark = SparkSession.builder.appName("datapilot-pipeline").getOrCreate()
    spark.conf.set("spark.sql.ansi.enabled", "false")  # invalid casts -> null, checked below
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    return spark


def _trim(c: Any) -> Any:
    return F.regexp_replace(c, WS, "")


def parse(c: Any, type_: str) -> Any:
    t = _trim(c)
    if type_ == "string":
        return c
    if type_ == "integer":
        dec = t.cast("decimal(38,0)")
        ok = t.rlike(INT_RE) & dec.between(-(2**63), 2**63 - 1)
        return F.when(ok, dec.cast("bigint"))
    num = F.when(t.rlike(NUM_RE), t.cast("decimal(38,18)"))
    if type_ == "decimal":
        return num.cast("decimal(38,18)")
    if type_ == "float":
        d = F.when(t.rlike(NUM_RE), t.cast("double"))
        finite = (d == 0) | (F.abs(d).between(2.2250738585072014e-308, 1.7976931348623157e308))
        return F.when(finite, d)
    if type_ == "boolean":
        return F.when(t.isin("true", "True", "TRUE"), F.lit(True)).when(
            t.isin("false", "False", "FALSE"), F.lit(False)
        )
    if type_ == "date":
        return F.when(t.rlike(DATE_RE), F.to_date(t, "yyyy-MM-dd"))
    if type_ == "timestamp":
        norm = F.regexp_replace(t, "T", " ")
        return F.when(t.rlike(TS_RE), F.to_timestamp(norm, "yyyy-MM-dd HH:mm:ss[.SSSSSS]"))
    raise ValueError(type_)


def literal(value: Any, type_: str) -> Any:
    if value is None:
        return None
    if type_ in {"date", "timestamp", "decimal"}:
        return parse(F.lit(str(value)), type_)
    if type_ == "float":
        return F.lit(float(value))
    return F.lit(value)


class Rejected:
    def __init__(self) -> None:
        self.frames: list[DataFrame] = []
        self.source: DataFrame | None = None  # raw input text by _dp_row (original records)

    def add(self, frame: DataFrame, violation: Any, step: str, reason: Any, column: Any) -> None:
        data = [c for c in frame.columns if c != ROW]
        self.frames.append(
            frame.filter(violation).select(
                F.col(ROW).alias("input_row"),
                F.lit(step).alias("step_id"),
                (column if not isinstance(column, str) else F.lit(column)).alias("affected_column"),
                (reason if not isinstance(reason, str) else F.lit(reason)).alias("reason"),
                F.to_json(F.struct(*[F.col(c) for c in data])).alias("record"),
            )
        )

    def count(self) -> int:
        return sum(f.count() for f in self.frames)

    def union(self, spark: SparkSession) -> DataFrame:
        schema = (
            "input_row bigint, step_id string, affected_column string, reason string, record string"
        )
        result = spark.createDataFrame([], schema)
        for frame in self.frames:
            result = result.unionByName(frame)
        return result

    def breakdown(self, spark: SparkSession) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for row in self.union(spark).groupBy("step_id", "reason").count().collect():
            out.setdefault(row["step_id"], {})[row["reason"]] = int(row["count"])
        return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def read_input(
    spark: SparkSession,
    path: str,
    schema: Sequence[tuple[str, str]],
    *,
    delimiter: str,
    header: bool,
    encoding: str,
    rejected: Rejected,
) -> tuple[DataFrame, int]:
    names = [n for n, _ in schema]
    text_schema = T.StructType([T.StructField(n, T.StringType()) for n in names])
    raw = spark.read.csv(
        path,
        schema=text_schema,
        header=header,
        sep=delimiter,
        encoding=encoding,
        mode="FAILFAST",
        enforceSchema=not header,
        nullValue=None,
        emptyValue="",
    )
    indexed = raw.rdd.zipWithIndex().map(lambda pair: (*pair[0], pair[1] + 1))
    frame = spark.createDataFrame(
        indexed, T.StructType([*text_schema.fields, T.StructField(ROW, T.LongType())])
    )
    rejected.source = frame.select(
        ROW, *[F.when(F.col(n) == "", None).otherwise(F.col(n)).alias(n) for n in names]
    )
    frame = frame.select(
        ROW, *[F.when(F.col(n).isin(NULL_TOKENS), None).otherwise(F.col(n)).alias(n) for n in names]
    )
    total = frame.count()
    reasons = [
        F.when(
            F.col(n).isNotNull() & parse(F.col(n), t).isNull(), F.lit(f"invalid {t} in column {n}")
        )
        for n, t in schema
        if t != "string"
    ]
    reason = F.coalesce(*reasons) if reasons else F.lit(None).cast("string")
    bad_cols = [
        F.when(F.col(n).isNotNull() & parse(F.col(n), t).isNull(), F.lit(n))
        for n, t in schema
        if t != "string"
    ]
    bad_col = F.coalesce(*bad_cols) if bad_cols else F.lit(None).cast("string")
    with_reason = frame.withColumn("_dp_reason", reason).withColumn("_dp_col", bad_col)
    rejected.add(
        with_reason.drop("_dp_reason", "_dp_col"),
        with_reason["_dp_reason"].isNotNull(),
        "input",
        with_reason["_dp_reason"],
        with_reason["_dp_col"],
    )
    parsed = with_reason.filter(F.col("_dp_reason").isNull()).select(
        ROW, *[parse(F.col(n), t).alias(n) for n, t in schema]
    )
    return parsed, total


def _fail_or_reject(
    frame: DataFrame,
    violation: Any,
    *,
    step: str,
    reason: str,
    column: Any,
    on_failure: str,
    rejected: Rejected,
) -> DataFrame:
    if frame.filter(violation).limit(1).count() == 0:
        return frame
    if on_failure == "fail_pipeline":
        raise PipelineFailure(step, reason)
    rejected.add(frame, violation, step, reason, column)
    return frame.filter(~violation)


def select_columns(frame: DataFrame, columns: Sequence[str]) -> DataFrame:
    return frame.select(ROW, *columns)


def rename_columns(frame: DataFrame, mapping: dict[str, str]) -> DataFrame:
    return frame.select(*[F.col(c).alias(mapping.get(c, c)) for c in frame.columns])


def remove_duplicates(frame: DataFrame, subset: Sequence[str] | None, keep: str) -> DataFrame:
    keys = list(subset) if subset is not None else [c for c in frame.columns if c != ROW]
    order = F.col(ROW).asc() if keep == "first" else F.col(ROW).desc()
    window = Window.partitionBy(*keys).orderBy(order)
    return (
        frame.withColumn("_dp_rn", F.row_number().over(window)).filter("_dp_rn = 1").drop("_dp_rn")
    )


def drop_missing(frame: DataFrame, columns: Sequence[str]) -> DataFrame:
    return frame.dropna(how="any", subset=list(columns))


def fill_constant(frame: DataFrame, columns: Sequence[str], values: dict[str, Any]) -> DataFrame:
    for c in columns:
        frame = frame.withColumn(c, F.coalesce(F.col(c), values[c]))
    return frame


def fill_statistic(frame: DataFrame, columns: Sequence[str], statistic: str) -> DataFrame:
    for c in columns:
        if statistic == "mean":
            value = frame.agg(F.avg(c)).first()[0]
        elif statistic == "median":
            value = frame.agg(F.median(c)).first()[0]  # exact percentile (Spark >= 3.4)
        else:
            top = (
                frame.filter(F.col(c).isNotNull())
                .groupBy(c)
                .count()
                .orderBy(F.col("count").desc(), F.col(c).asc())
                .first()
            )
            value = top[0] if top else None
        if value is not None:
            frame = frame.withColumn(c, F.coalesce(F.col(c), F.lit(value)))
    return frame


def _cast(c: Any, source: str, target: str) -> Any:
    if source == target:
        return c
    if target == "string":
        if source == "boolean":
            return F.when(c, F.lit("true")).when(~c, F.lit("false"))
        if source == "date":
            return F.date_format(c, "yyyy-MM-dd")
        return c.cast("string")
    if source == "string":
        return parse(c, target)
    if source == "boolean" and target == "integer":
        return F.when(c, F.lit(1)).when(~c, F.lit(0)).cast("bigint")
    if source == "integer" and target == "boolean":
        return F.when(c == 0, F.lit(False)).when(c == 1, F.lit(True))
    if target == "integer":
        ok = (c == F.floor(c)) & (c >= -(2**63)) & (c < 2**63)
        return F.when(ok, c.cast("bigint"))
    if target == "float":
        d = c.cast("double")
        if source == "integer":
            return d
        return F.when(
            (d == 0) | F.abs(d).between(2.2250738585072014e-308, 1.7976931348623157e308), d
        )
    if target == "decimal":
        return c.cast("decimal(38,18)")
    return c.cast("date" if target == "date" else "timestamp")


def cast_types(
    frame: DataFrame,
    casts: Sequence[tuple[str, str, str]],
    *,
    on_error: str,
    step: str,
    rejected: Rejected,
) -> DataFrame:
    converted = {c: _cast(F.col(c), s, t) for c, s, t in casts}
    bad = {c: F.col(c).isNotNull() & converted[c].isNull() for c, _, _ in casts}
    if on_error != "set_null":
        any_bad = F.lit(False)
        for flag in bad.values():
            any_bad = any_bad | flag
        reason = F.coalesce(
            *[F.when(bad[c], F.lit(f"cannot cast {c} to {t}")) for c, _, t in casts]
        )
        affected = F.coalesce(*[F.when(bad[c], F.lit(c)) for c, _, _ in casts])
        if frame.filter(any_bad).limit(1).count():
            if on_error == "fail_pipeline":
                raise PipelineFailure(step, "rows could not be cast")
            rejected.add(frame, any_bad, step, reason, affected)
            frame = frame.filter(~any_bad)
    for c, expr in converted.items():
        frame = frame.withColumn(c, expr)
    return frame


def trim_whitespace(frame: DataFrame, columns: Sequence[str]) -> DataFrame:
    for c in columns:
        frame = frame.withColumn(c, _trim(F.col(c)))
    return frame


def _condition(column: str, op: str, value: Any) -> Any:
    c = F.col(column)
    if op == "is_null":
        return c.isNull()
    if op == "not_null":
        return c.isNotNull()
    if op in {"in", "not_in"}:
        expr = c.isin(*value)
        return F.coalesce(~expr if op == "not_in" else expr, F.lit(False))
    ops = {
        "eq": c == value,
        "ne": c != value,
        "gt": c > value,
        "gte": c >= value,
        "lt": c < value,
        "lte": c <= value,
    }
    return F.coalesce(ops[op], F.lit(False))


def filter_rows(
    frame: DataFrame, conditions: Sequence[tuple[str, str, Any]], combine: str
) -> DataFrame:
    exprs = [_condition(c, op, v) for c, op, v in conditions]
    result = exprs[0]
    for expr in exprs[1:]:
        result = (result & expr) if combine == "and" else (result | expr)
    return frame.filter(result)


def validate_not_null(frame: DataFrame, columns: Sequence[str], **kw: Any) -> DataFrame:
    violation = F.lit(False)
    for c in columns:
        violation = violation | F.col(c).isNull()
    first_null = F.coalesce(*[F.when(F.col(c).isNull(), F.lit(c)) for c in columns])
    return _fail_or_reject(
        frame, violation, reason=f"null in {', '.join(columns)}", column=first_null, **kw
    )


def validate_range(
    frame: DataFrame, column: str, low: Any, high: Any, inclusive: bool, **kw: Any
) -> DataFrame:
    c = F.col(column)
    out = F.lit(False)
    if low is not None:
        out = out | ((c < low) if inclusive else (c <= low))
    if high is not None:
        out = out | ((c > high) if inclusive else (c >= high))
    return _fail_or_reject(
        frame, c.isNotNull() & out, reason=f"{column} out of range", column=column, **kw
    )


def validate_unique(frame: DataFrame, columns: Sequence[str], **kw: Any) -> DataFrame:
    notnull = F.lit(True)
    for c in columns:
        notnull = notnull & F.col(c).isNotNull()
    counted = frame.withColumn("_dp_n", F.count(F.lit(1)).over(Window.partitionBy(*columns)))
    violation = notnull & (F.col("_dp_n") > 1)
    return _fail_or_reject(
        counted,
        violation,
        reason=f"duplicate {', '.join(columns)}",
        column=", ".join(columns),
        **kw,
    ).drop("_dp_n")


def validate_allowed_values(
    frame: DataFrame, column: str, values: Sequence[Any], **kw: Any
) -> DataFrame:
    c = F.col(column)
    return _fail_or_reject(
        frame,
        c.isNotNull() & ~c.isin(*values),
        reason=f"{column} not allowed",
        column=column,
        **kw,
    )


def check_quality(total: int, count: int, max_ratio: float) -> None:
    """Spec 1.0 (legacy) threshold, unchanged."""
    if total and count / total > max_ratio:
        raise PipelineFailure(
            "quality", f"{count} of {total} rows rejected (max ratio {max_ratio})"
        )


def data_warnings(rows_read: int, rows_rejected: int, rows_written: int) -> list[dict[str, Any]]:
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
    spark: SparkSession,
    policy: dict[str, Any],
    total: int,
    rejected: Rejected,
    rows_written: int,
) -> dict[str, Any]:
    """Same semantics and integer arithmetic as the pandas runtime's apply_failure_policy."""
    count = rejected.count()
    breakdown = rejected.breakdown(spark)
    details: dict[str, Any] = {"rows_read": total, "rows_rejected": count, "rejections": breakdown}
    mode = policy["mode"]
    warnings: list[dict[str, Any]] = []
    if mode == "legacy_max_ratio":
        try:
            check_quality(total, count, policy["max_ratio"])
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
        "rows_rejected": count,
        "warnings": warnings,
        "rejections": breakdown,
    }


def write_output(frame: DataFrame, columns: Sequence[str], path: str) -> None:
    frame.orderBy(ROW).select(*columns).coalesce(1).write.mode("errorifexists").csv(
        path, header=True
    )


def write_rejected(spark: SparkSession, rejected: Rejected, path: str) -> None:
    rows = rejected.union(spark)
    if rejected.source is not None:
        source = rejected.source
        data = [c for c in source.columns if c != ROW]
        originals = source.select(
            F.col(ROW).alias("input_row"),
            F.to_json(F.struct(*[F.col(c) for c in data])).alias("original_record"),
        )
        rows = rows.join(originals, "input_row", "left")
    rows.orderBy("input_row").coalesce(1).write.mode("errorifexists").csv(path, header=True)


def guard_review(review_required: bool) -> None:
    # No override: a review-required version is never execution-ready (resolve and recompile).
    if review_required:
        raise PipelineFailure(
            "review", "this plan version requires human review and is not approved"
        )
