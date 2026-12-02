"""PostgreSQL target (>= 15): ``pipeline.sql`` + ``load_input.sql``.

One transaction; each step materialises a temporary table ``dp_s<k>`` from the previous one, in
spec order. Rejections go to ``dp_rejected_rows``; ``fail_pipeline`` and a failing pipeline-level
failure policy raise inside the transaction, so nothing is written. The run summary (status,
warnings, counts) is emitted as ``NOTICE: datapilot_summary {json}`` and selected at the end. Strict parsers are ``pg_temp`` functions with
the same rules as the pandas runtime. Every identifier is double-quoted and every literal
single-quoted and typed; free text never reaches the script.
"""

from __future__ import annotations

from typing import Any

from app.compiler.analysis import Analysis, removal_kind
from app.compiler.render import Provenance, qi, ql
from app.compiler.runtime.pandas_runtime import NULL_TOKENS
from app.pipelines.quality import LEGACY_MODE, effective
from app.pipelines.spec import (
    CastTypesStep,
    CsvSource,
    FilterRowsStep,
    HandleMissingStep,
    PipelineSpec,
    PostgresOutput,
    RemoveDuplicatesStep,
    RenameColumnsStep,
    SelectColumnsStep,
    TrimWhitespaceStep,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
)

ROW = "_dp_row"
WS = "E' \\t\\n\\r'"
SQL_TYPES = {
    "string": "text",
    "integer": "bigint",
    "float": "double precision",
    "decimal": "numeric",
    "boolean": "boolean",
    "date": "date",
    "timestamp": "timestamp",
}
_NUM = r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]{1,4})?$"

HELPERS = f"""CREATE FUNCTION pg_temp.dp_trim(t text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT btrim(t, {WS}) $$;
CREATE FUNCTION pg_temp.dp_int(t text) RETURNS bigint LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN pg_temp.dp_trim(t) ~ '^[+-]?[0-9]+$' THEN
    CASE WHEN pg_temp.dp_trim(t)::numeric BETWEEN -9223372036854775808 AND 9223372036854775807
      THEN pg_temp.dp_trim(t)::numeric::bigint END END $$;
CREATE FUNCTION pg_temp.dp_num(t text) RETURNS numeric LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN pg_temp.dp_trim(t) ~ '{_NUM}' THEN pg_temp.dp_trim(t)::numeric END $$;
CREATE FUNCTION pg_temp.dp_f8(n numeric) RETURNS double precision LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN n = 0 OR abs(n) BETWEEN 2.2250738585072014e-308 AND 1.7976931348623157e308
    THEN n::double precision END $$;
CREATE FUNCTION pg_temp.dp_float(t text) RETURNS double precision LANGUAGE sql IMMUTABLE AS $$
  SELECT pg_temp.dp_f8(pg_temp.dp_num(t)) $$;
CREATE FUNCTION pg_temp.dp_bool(t text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN pg_temp.dp_trim(t) IN ('true', 'True', 'TRUE') THEN true
              WHEN pg_temp.dp_trim(t) IN ('false', 'False', 'FALSE') THEN false END $$;
CREATE FUNCTION pg_temp.dp_ymd(y int, m int, d int) RETURNS date LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN y >= 1 AND m BETWEEN 1 AND 12 THEN
    CASE WHEN d BETWEEN 1 AND extract(day FROM make_date(y, m, 1) + interval '1 month - 1 day')
      THEN make_date(y, m, d) END END $$;
CREATE FUNCTION pg_temp.dp_date(t text) RETURNS date LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN pg_temp.dp_trim(t) ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$' THEN pg_temp.dp_ymd(
    substr(pg_temp.dp_trim(t), 1, 4)::int, substr(pg_temp.dp_trim(t), 6, 2)::int,
    substr(pg_temp.dp_trim(t), 9, 2)::int) END $$;
CREATE FUNCTION pg_temp.dp_ts(t text) RETURNS timestamp LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN pg_temp.dp_trim(t)
      ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[ T][0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}(\\.[0-9]{{1,6}})?$'
    THEN CASE WHEN pg_temp.dp_date(substr(pg_temp.dp_trim(t), 1, 10)) IS NOT NULL
      AND substr(pg_temp.dp_trim(t), 12, 2)::int <= 23
      AND substr(pg_temp.dp_trim(t), 15, 2)::int <= 59
      AND substr(pg_temp.dp_trim(t), 18, 2)::int <= 59
      THEN replace(pg_temp.dp_trim(t), 'T', ' ')::timestamp END END $$;
"""

PARSERS = {
    "integer": "pg_temp.dp_int",
    "float": "pg_temp.dp_float",
    "decimal": "pg_temp.dp_num",
    "boolean": "pg_temp.dp_bool",
    "date": "pg_temp.dp_date",
    "timestamp": "pg_temp.dp_ts",
}


def lit(value: Any, type_: str) -> str:
    """A typed SQL literal for a spec scalar of a column of ``type_``."""
    if value is None:
        return f"NULL::{SQL_TYPES[type_]}"
    if type_ == "boolean":
        return "TRUE" if value else "FALSE"
    if type_ == "integer":
        return f"{int(value)}::bigint"
    if type_ == "float":
        return f"{ql(repr(float(value)))}::double precision"
    if type_ == "decimal":
        text = repr(value) if isinstance(value, float) else str(value)
        return f"{ql(text)}::numeric"
    if type_ == "date":
        return f"pg_temp.dp_date({ql(str(value))})"
    if type_ == "timestamp":
        return f"pg_temp.dp_ts({ql(str(value))})"
    return f"{ql(str(value))}::text"


def _json_expr(name: str, type_: str) -> str:
    if type_ in {"decimal", "date", "timestamp"}:
        return f"{qi(name)}::text AS {qi(name)}"
    return qi(name)


def _cast_expr(col: str, source: str, target: str) -> str:
    c = qi(col)
    if source == target:
        return c
    if target == "string":
        if source == "integer":
            return f"{c}::text"
        if source == "boolean":
            return f"CASE WHEN {c} THEN 'true' WHEN NOT {c} THEN 'false' END"
        return f"{c}::text"  # date (ISO datestyle is set for the transaction)
    if source == "string":
        return f"{PARSERS[target]}({c})"
    if source == "boolean" and target == "integer":
        return f"CASE WHEN {c} THEN 1::bigint WHEN NOT {c} THEN 0::bigint END"
    if source == "integer" and target == "boolean":
        return f"CASE {c} WHEN 0 THEN false WHEN 1 THEN true END"
    if target == "integer" and source == "float":
        return (
            f"CASE WHEN {c} = trunc({c}) AND {c} >= -9223372036854775808::double precision "
            f"AND {c} < 9223372036854775808::double precision THEN {c}::bigint END"
        )
    if target == "integer" and source == "decimal":
        return (
            f"CASE WHEN {c} = trunc({c}) AND {c} BETWEEN -9223372036854775808 "
            f"AND 9223372036854775807 THEN {c}::bigint END"
        )
    if target == "float":
        return f"{c}::double precision" if source == "integer" else f"pg_temp.dp_f8({c})"
    if target == "decimal" and source == "integer":
        return f"{c}::numeric"
    if (source, target) in {("date", "timestamp"), ("timestamp", "date")}:
        return f"{c}::{SQL_TYPES[target]}"
    raise ValueError(f"cast {source} -> {target} is not compilable")  # guarded by analysis


_CMP = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def _collate(type_: str) -> str:
    return ' COLLATE "C"' if type_ == "string" else ""


class _Script:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.k = 0
        self.removals: list[tuple[str, int, int]] = []  # (kind, table before, table after)

    @property
    def cur(self) -> str:
        return f"dp_s{self.k}"

    def next_table(self, select: str) -> None:
        self.k += 1
        self.lines.append(f"CREATE TEMP TABLE dp_s{self.k} ON COMMIT DROP AS {select};")

    def reject_or_fail(
        self,
        violation: str,
        *,
        step: str,
        reason: str,
        on_failure: str,
        columns: dict[str, Any],
        column: str,
    ) -> None:
        """``column``: SQL expression naming the affected column for each violating row."""
        if on_failure == "fail_pipeline":
            body = (
                f" BEGIN IF EXISTS (SELECT 1 FROM {self.cur} WHERE {violation}) THEN RAISE "
                f"EXCEPTION 'datapilot step % failed: %', {ql(step)}, {ql(reason)}; END IF; END "
            )
            self.lines.append(f"DO {dollar_quote(body)};")
            return
        json_cols = ", ".join(_json_expr(n, s.type) for n, s in columns.items())
        self.lines.append(
            f"INSERT INTO dp_rejected_rows SELECT j.{ROW}, {ql(step)}, j._dp_col, {ql(reason)}, "
            f"to_jsonb(j) - {ql(ROW)} - '_dp_col' FROM (SELECT {ROW}, {json_cols}, {column} "
            f"AS _dp_col FROM {self.cur} WHERE {violation}) j;"
        )
        self.next_table(f"SELECT * FROM dp_s{self.k} WHERE NOT ({violation})")


def dollar_quote(body: str) -> str:
    """Dollar-quote a DO body with a tag that does not occur in it (literals inside the body
    are user data and could contain ``$$``)."""
    n = 0
    while True:
        tag = f"$dp{n}$" if n else "$dp$"
        if tag not in body:
            return f"{tag}{body}{tag}"
        n += 1


def _data_cols(columns: dict[str, Any]) -> str:
    return ", ".join(qi(n) for n in columns)


def _review_guard(prov: Provenance) -> list[str]:
    """Review-required versions are never execution-ready: the script aborts (rolling back the
    transaction) before reading or writing any table. There is no override."""
    if not prov.requires_review:
        return []
    return [
        "DO $dp_review$ BEGIN RAISE EXCEPTION 'datapilot: this plan version requires human "
        "review and is not approved for execution'; END $dp_review$;",
    ]


def generate(spec: PipelineSpec, analysis: Analysis, prov: Provenance) -> dict[str, str]:
    s = _Script()
    out = s.lines
    out += [
        prov.sql_header("sql"),
        "-- Bindings: run with psql (or any client) on the destination database, in a session",
        "-- whose search_path contains the input table dp_input (see load_input.sql).",
        "\\set ON_ERROR_STOP on",
        "BEGIN;",
        *_review_guard(prov),
        "SET LOCAL datestyle = 'ISO, YMD';",
        "SET LOCAL standard_conforming_strings = on;",
        HELPERS.rstrip(),
        "CREATE TEMP TABLE dp_rejected_rows (input_row bigint, step_id text, "
        "affected_column text, reason text, record jsonb) ON COMMIT DROP;",
        "-- input: null tokens, strict typed parsing; unparseable rows are rejected (step input)",
    ]
    tokens = ", ".join(ql(t) for t in sorted(NULL_TOKENS))
    raw = [
        f"CASE WHEN {qi(n)} IN ({tokens}) THEN NULL ELSE {qi(n)} END AS {qi(n)}"
        for n, _ in analysis.input_columns
    ]
    out.append(
        f"CREATE TEMP TABLE dp_raw ON COMMIT DROP AS SELECT {ROW}, {', '.join(raw)} FROM dp_input;"
    )
    reasons = [
        f"CASE WHEN {qi(n)} IS NOT NULL AND {PARSERS[t]}({qi(n)}) IS NULL "
        f"THEN {ql(f'invalid {t} in column {n}')} END"
        for n, t in analysis.input_columns
        if t != "string"
    ]
    reason = f"COALESCE({', '.join(reasons)})" if reasons else "NULL::text"
    bad_cols = [
        f"CASE WHEN {qi(n)} IS NOT NULL AND {PARSERS[t]}({qi(n)}) IS NULL THEN {ql(n)} END"
        for n, t in analysis.input_columns
        if t != "string"
    ]
    bad_col = f"COALESCE({', '.join(bad_cols)})" if bad_cols else "NULL::text"
    out.append(
        f"INSERT INTO dp_rejected_rows SELECT j.{ROW}, 'input', j._dp_col, j._dp_reason, "
        f"to_jsonb(j) - '{ROW}' - '_dp_reason' - '_dp_col' FROM (SELECT *, {reason} AS "
        f"_dp_reason, {bad_col} AS _dp_col FROM dp_raw) j WHERE j._dp_reason IS NOT NULL;"
    )
    parsed = [
        qi(n) if t == "string" else f"{PARSERS[t]}({qi(n)}) AS {qi(n)}"
        for n, t in analysis.input_columns
    ]
    out.append(
        f"CREATE TEMP TABLE dp_s0 ON COMMIT DROP AS SELECT {ROW}, {', '.join(parsed)} FROM dp_raw "
        f"WHERE {reason} IS NULL;"
    )
    for ctx in analysis.steps:
        step, p, cols = ctx.step, ctx.step.params, ctx.before
        out.append(f"-- step {ctx.index + 1}: {step.id} ({step.op})")
        kind = removal_kind(step)
        k_before = s.k
        fail = {
            "step": step.id,
            "on_failure": getattr(p, "on_failure", "reject_row"),
            "columns": cols,
        }
        if isinstance(step, SelectColumnsStep):
            s.next_table(f"SELECT {ROW}, {', '.join(qi(c) for c in p.columns)} FROM {s.cur}")
        elif isinstance(step, RenameColumnsStep):
            parts = [f"{qi(n)} AS {qi(p.mapping[n])}" if n in p.mapping else qi(n) for n in cols]
            s.next_table(f"SELECT {ROW}, {', '.join(parts)} FROM {s.cur}")
        elif isinstance(step, RemoveDuplicatesStep):
            keys = list(p.subset) if p.subset is not None else list(cols)
            order = "ASC" if p.keep == "first" else "DESC"
            s.next_table(
                f"SELECT {ROW}, {_data_cols(cols)} FROM (SELECT *, row_number() OVER "
                f"(PARTITION BY {', '.join(qi(k) for k in keys)} ORDER BY {ROW} {order}) "
                f"AS _dp_rn FROM {s.cur}) t WHERE _dp_rn = 1"
            )
        elif isinstance(step, HandleMissingStep):
            if p.strategy == "drop_row":
                cond = " AND ".join(f"{qi(c)} IS NOT NULL" for c in p.columns)
                s.next_table(f"SELECT * FROM {s.cur} WHERE {cond}")
            else:
                fills: dict[str, str] = {}
                for c in p.columns:
                    t = cols[c].type
                    if p.strategy == "fill_constant":
                        fills[c] = lit(p.value, t)
                    elif p.strategy == "fill_mean":
                        fills[c] = f"(SELECT avg({qi(c)}) FROM {s.cur})"
                    elif p.strategy == "fill_median":
                        fills[c] = (
                            f"(SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY {qi(c)}) "
                            f"FROM {s.cur})"
                        )
                    else:
                        fills[c] = (
                            f"(SELECT {qi(c)} FROM {s.cur} WHERE {qi(c)} IS NOT NULL GROUP BY "
                            f"{qi(c)} ORDER BY count(*) DESC, {qi(c)}{_collate(t)} ASC LIMIT 1)"
                        )
                parts = [
                    f"COALESCE({qi(n)}, {fills[n]}) AS {qi(n)}" if n in fills else qi(n)
                    for n in cols
                ]
                s.next_table(f"SELECT {ROW}, {', '.join(parts)} FROM {s.cur}")
        elif isinstance(step, CastTypesStep):
            casts = {c: (cols[c].type, t) for c, t in p.casts.items()}
            conv = {c: _cast_expr(c, frm, to) for c, (frm, to) in casts.items()}
            bad = {c: f"({qi(c)} IS NOT NULL AND {conv[c]} IS NULL)" for c in casts}
            if p.on_error == "set_null":
                parts = [f"{conv[n]} AS {qi(n)}" if n in conv else qi(n) for n in cols]
                s.next_table(f"SELECT {ROW}, {', '.join(parts)} FROM {s.cur}")
            else:
                any_bad = " OR ".join(bad.values())
                if p.on_error == "fail_pipeline":
                    s.reject_or_fail(
                        any_bad,
                        step=step.id,
                        reason="rows could not be cast",
                        on_failure="fail_pipeline",
                        columns=cols,
                        column="NULL::text",
                    )
                else:
                    reason_expr = (
                        "COALESCE("
                        + ", ".join(
                            f"CASE WHEN {bad[c]} THEN {ql(f'cannot cast {c} to {t}')} END"
                            for c, (_, t) in casts.items()
                        )
                        + ")"
                    )
                    record = ", ".join(
                        f"CASE WHEN {bad[n]} THEN to_jsonb({qi(n)}{'::text' if casts[n][0] in {'decimal', 'date', 'timestamp'} else ''}) "
                        f"ELSE to_jsonb({conv[n]}{'::text' if casts[n][1] in {'decimal', 'date', 'timestamp'} else ''}) END AS {qi(n)}"
                        if n in casts
                        else _json_expr(n, cols[n].type)
                        for n in cols
                    )
                    col_expr = (
                        "COALESCE("
                        + ", ".join(f"CASE WHEN {bad[c]} THEN {ql(c)} END" for c in casts)
                        + ")"
                    )
                    out.append(
                        f"INSERT INTO dp_rejected_rows SELECT j.{ROW}, {ql(step.id)}, j._dp_col, "
                        f"j._dp_reason, to_jsonb(j) - {ql(ROW)} - '_dp_reason' - '_dp_col' FROM "
                        f"(SELECT {ROW}, {record}, {reason_expr} AS _dp_reason, {col_expr} AS "
                        f"_dp_col FROM {s.cur} WHERE {any_bad}) j;"
                    )
                parts = [f"{conv[n]} AS {qi(n)}" if n in conv else qi(n) for n in cols]
                s.next_table(f"SELECT {ROW}, {', '.join(parts)} FROM {s.cur} WHERE NOT ({any_bad})")
        elif isinstance(step, TrimWhitespaceStep):
            parts = [
                f"pg_temp.dp_trim({qi(n)}) AS {qi(n)}" if n in p.columns else qi(n) for n in cols
            ]
            s.next_table(f"SELECT {ROW}, {', '.join(parts)} FROM {s.cur}")
        elif isinstance(step, FilterRowsStep):
            conds = []
            for c in p.conditions:
                t = cols[c.column].type
                col = qi(c.column)
                if c.operator == "is_null":
                    conds.append(f"({col} IS NULL)")
                elif c.operator == "not_null":
                    conds.append(f"({col} IS NOT NULL)")
                elif c.operator in {"in", "not_in"}:
                    values = c.value if isinstance(c.value, list) else [c.value]
                    neg = "NOT " if c.operator == "not_in" else ""
                    items = ", ".join(lit(v, t) for v in values)
                    conds.append(f"COALESCE({col} {neg}IN ({items}), false)")
                else:
                    conds.append(
                        f"COALESCE({col}{_collate(t)} {_CMP[c.operator]} {lit(c.value, t)}, false)"
                    )
            join = " AND " if p.combine == "and" else " OR "
            s.next_table(f"SELECT * FROM {s.cur} WHERE {join.join(conds)}")
        elif isinstance(step, ValidateNotNullStep):
            violation = " OR ".join(f"{qi(c)} IS NULL" for c in p.columns)
            first_null = (
                "COALESCE("
                + ", ".join(f"CASE WHEN {qi(c)} IS NULL THEN {ql(c)} END" for c in p.columns)
                + ")"
            )
            s.reject_or_fail(
                f"({violation})",
                reason=f"null in {', '.join(p.columns)}",
                column=first_null,
                **fail,
            )
        elif isinstance(step, ValidateRangeStep):
            t = cols[p.column].type
            col = qi(p.column)
            parts = []
            if p.min is not None:
                parts.append(f"{col} {'<' if p.inclusive else '<='} {lit(p.min, t)}")
            if p.max is not None:
                parts.append(f"{col} {'>' if p.inclusive else '>='} {lit(p.max, t)}")
            violation = f"({col} IS NOT NULL AND ({' OR '.join(parts)}))"
            s.reject_or_fail(
                violation, reason=f"{p.column} out of range", column=ql(p.column), **fail
            )
        elif isinstance(step, ValidateUniqueStep):
            key_list = ", ".join(qi(c) for c in p.columns)
            notnull = " AND ".join(f"{qi(c)} IS NOT NULL" for c in p.columns)
            s.next_table(
                f"SELECT *, ({notnull} AND count(*) OVER (PARTITION BY {key_list}) > 1) "
                f"AS _dp_dup FROM {s.cur}"
            )
            dup_cols = dict(cols)
            s.reject_or_fail(
                "_dp_dup",
                reason=f"duplicate {', '.join(p.columns)}",
                step=step.id,
                on_failure=p.on_failure,
                columns=dup_cols,
                column=ql(", ".join(p.columns)),
            )
            s.next_table(f"SELECT {ROW}, {_data_cols(cols)} FROM {s.cur}")
        elif isinstance(step, ValidateAllowedValuesStep):
            t = cols[p.column].type
            items = ", ".join(lit(v, t) for v in p.values)
            violation = f"({qi(p.column)} IS NOT NULL AND {qi(p.column)} NOT IN ({items}))"
            s.reject_or_fail(
                violation, reason=f"{p.column} not allowed", column=ql(p.column), **fail
            )
        if kind and s.k != k_before:
            s.removals.append((kind, k_before, s.k))
    out += _failure_policy(spec, s)
    final = analysis.output_columns
    select_final = f"SELECT {_data_cols(final)} FROM {s.cur} ORDER BY {ROW}"
    if isinstance(spec.output, PostgresOutput):
        target = f"{qi(spec.output.schema_name)}.{qi(spec.output.table)}"
        out.append("-- destination (registered connection: run this script on that database)")
        if spec.output.mode == "fail_if_exists":
            ddl = ", ".join(f"{qi(n)} {SQL_TYPES[c.type]}" for n, c in final.items())
            out.append(f"CREATE TABLE {target} ({ddl});")
        elif spec.output.mode == "replace":
            out.append(f"DELETE FROM {target};")
        out.append(f"INSERT INTO {target} ({_data_cols(final)}) {select_final};")
    else:
        out.append("-- output binding: dp_output (no row order; export with your own ORDER BY)")
        out.append(f"CREATE TABLE dp_output AS {select_final};")
    if spec.quality.rejected_rows_output:
        original = ", ".join(f"{ql(n)}, NULLIF(i.{qi(n)}, '')" for n, _ in analysis.input_columns)
        out.append(
            "CREATE TABLE dp_rejected AS SELECT r.input_row, r.step_id, r.affected_column, "
            f"r.reason, r.record, jsonb_build_object({original}) AS original_record "
            f"FROM dp_rejected_rows r JOIN dp_input i ON i.{ROW} = r.input_row "
            "ORDER BY r.input_row;"
        )
    out += [
        "SELECT status, failure_policy, rows_read, rows_written, rows_rejected, rows_filtered, "
        "rows_deduplicated, warnings FROM dp_summary;",
        "COMMIT;",
        "",
    ]
    return {"pipeline.sql": "\n".join(out), "load_input.sql": _loader(spec, analysis, prov)}


def _failure_policy(spec: PipelineSpec, s: _Script) -> list[str]:
    """Run summary + pipeline-level failure policy (same integer arithmetic as the runtimes).
    Runs before any output is written; a failure raises and rolls everything back."""
    policy = effective(spec.quality)
    removed: dict[str, list[str]] = {"rows_filtered": [], "rows_deduplicated": []}
    for kind, before, after in s.removals:
        removed[kind].append(
            f"(SELECT count(*) FROM dp_s{before}) - (SELECT count(*) FROM dp_s{after})"
        )
    filtered = " + ".join(removed["rows_filtered"]) or "0"
    deduplicated = " + ".join(removed["rows_deduplicated"]) or "0"
    lines = [
        f"-- data quality and failure policy: {policy.mode}",
        "CREATE TEMP TABLE dp_summary ON COMMIT DROP AS SELECT 'succeeded'::text AS status, "
        f"{ql(policy.mode)}::text AS failure_policy, "
        "(SELECT count(*) FROM dp_input) AS rows_read, "
        f"(SELECT count(*) FROM {s.cur}) AS rows_written, "
        "(SELECT count(*) FROM dp_rejected_rows) AS rows_rejected, "
        f"({filtered})::bigint AS rows_filtered, ({deduplicated})::bigint AS rows_deduplicated, "
        "COALESCE((SELECT jsonb_object_agg(step_id, reasons) FROM (SELECT step_id, "
        "jsonb_object_agg(reason, n) AS reasons FROM (SELECT step_id, reason, count(*) AS n "
        "FROM dp_rejected_rows GROUP BY step_id, reason) a GROUP BY step_id) b), '{}'::jsonb) "
        "AS rejections, '[]'::jsonb AS warnings;",
    ]
    body = [
        " DECLARE s record; w jsonb := '[]'::jsonb; lim bigint;",
        "BEGIN",
        "  SELECT * INTO s FROM dp_summary;",
    ]
    detail = (
        "USING DETAIL = jsonb_build_object('rows_read', s.rows_read, 'rows_rejected', "
        "s.rows_rejected, 'rejections', s.rejections)::text"
    )
    if policy.mode == LEGACY_MODE:
        ratio = repr(float(policy.legacy_ratio or 0.0))
        body += [
            "  IF s.rows_read > 0 AND s.rows_rejected::double precision / "
            f"s.rows_read::double precision > {ratio}::double precision THEN",
            "    RAISE EXCEPTION 'datapilot quality failed: % of % rows rejected', "
            f"s.rows_rejected, s.rows_read {detail};",
            "  END IF;",
        ]
    elif policy.mode == "strict":
        body += [
            "  IF s.rows_rejected > 0 THEN",
            "    RAISE EXCEPTION 'datapilot quality failed: strict validation: % of % rows "
            f"violated a validation rule', s.rows_rejected, s.rows_read {detail};",
            "  END IF;",
        ]
    elif policy.basis_points is not None:
        bp = policy.basis_points
        pct = policy.runtime_literal()["threshold_percent"]
        body += [
            f"  lim := (s.rows_read * {bp}) / 10000;  -- integer division rounds down",
            f"  IF s.rows_rejected::numeric * 10000 > s.rows_read::numeric * {bp} THEN",
        ]
        if policy.mode == "reject_and_fail_above_threshold":
            body.append(
                "    RAISE EXCEPTION 'datapilot quality failed: % of % rows rejected; the limit "
                f"is % ({pct}%%)', s.rows_rejected, s.rows_read, lim {detail};"
            )
        else:
            body.append(
                "    w := w || jsonb_build_array(jsonb_build_object('code', "
                "'rejection_threshold_exceeded', 'message', format('%s of %s rows rejected, "
                f"above the warning threshold of {pct}%% (%s rows).', s.rows_rejected, "
                "s.rows_read, lim), 'rows_rejected', s.rows_rejected, 'limit_rows', lim, "
                f"'threshold_percent', {ql(pct)}));"
            )
        body.append("  END IF;")
    body += [
        "  IF s.rows_read = 0 THEN",
        """    w := w || '[{"code": "empty_input", "message": "The input contained no """
        """records."}]'::jsonb;""",
        "  ELSIF s.rows_rejected = s.rows_read THEN",
        """    w := w || '[{"code": "all_rows_rejected", "message": "Every input record """
        """was rejected."}]'::jsonb;""",
        "  ELSIF s.rows_written = 0 THEN",
        """    w := w || '[{"code": "empty_output", "message": "No records remain after """
        """filtering and deduplication."}]'::jsonb;""",
        "  END IF;",
        "  UPDATE dp_summary SET warnings = w, status = CASE WHEN jsonb_array_length(w) > 0 "
        "THEN 'succeeded_with_warnings' ELSE 'succeeded' END;",
        "  RAISE NOTICE 'datapilot_summary %', (SELECT to_jsonb(d) FROM dp_summary d)::text;",
        "END ",
    ]
    lines.append(f"DO {dollar_quote(chr(10).join(body))};")
    return lines


def _loader(spec: PipelineSpec, analysis: Analysis, prov: Provenance) -> str:
    options = spec.source.options if isinstance(spec.source, CsvSource) else None
    delimiter = options.delimiter if options else ","
    header = options.header if options else True
    encoding = "LATIN1" if options and options.encoding == "latin-1" else "UTF8"
    cols = ", ".join(f"{qi(n)} text" for n, _ in analysis.input_columns)
    names = ", ".join(qi(n) for n, _ in analysis.input_columns)
    delim = "E'\\t'" if delimiter == "\t" else ql(delimiter)
    header_opt = "HEADER MATCH" if header else "HEADER false"
    return "\n".join(
        [
            prov.sql_header("sql"),
            "-- Loads the input CSV into dp_input (all columns text; parsing happens in pipeline.sql).",
            "-- Usage: psql -f load_input.sql < /path/to/input.csv   (the CSV is read from stdin;",
            "-- psql expands no variables in copy meta-commands, so no path is embedded here).",
            "-- _dp_row numbers rows in file order (1-based); COPY inserts in file order.",
            "\\set ON_ERROR_STOP on",
            f"CREATE TABLE dp_input ({ROW} bigint GENERATED ALWAYS AS IDENTITY, {cols});",
            f"\\copy dp_input ({names}) FROM pstdin WITH (FORMAT csv, {header_opt}, "
            f"DELIMITER {delim}, ENCODING '{encoding}')",
            "",
        ]
    )
