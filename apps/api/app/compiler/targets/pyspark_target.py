"""PySpark target: ``pipeline_spark.py`` (literal-only calls) + ``datapilot_spark_runtime.py``.

Compile-only in DataPilot's verification environment (no Java/Spark available): generated code
is syntax- and structure-checked, never claimed as execution-tested.
"""

from __future__ import annotations

from importlib import resources
from typing import Any

from app.compiler.analysis import Analysis, removal_kind
from app.compiler.render import Provenance, py
from app.pipelines.quality import effective
from app.pipelines.spec import (
    CastTypesStep,
    CsvSource,
    FilterRowsStep,
    HandleMissingStep,
    PipelineSpec,
    RemoveDuplicatesStep,
    RenameColumnsStep,
    SelectColumnsStep,
    TrimWhitespaceStep,
    ValidateAllowedValuesStep,
    ValidateNotNullStep,
    ValidateRangeStep,
    ValidateUniqueStep,
)


def runtime_source() -> str:
    return resources.files("app.compiler.runtime").joinpath("pyspark_runtime.py").read_text("utf-8")


def _lit(value: Any, type_: str) -> str:
    if value is None:
        return "None"
    return f"rt.literal({py(value)}, {py(type_)})"


def _raw(value: Any, type_: str) -> str:
    """Plain Python value for isin()/comparisons where Spark needs a literal, not a Column."""
    if type_ == "float" and not isinstance(value, bool):
        return py(float(value))
    if type_ in {"date", "timestamp", "decimal"}:
        return _lit(value, type_)
    return py(value)


def _step(s: Any, before: dict[str, Any]) -> str:
    p = s.params
    fail = f"step={py(s.id)}, on_failure={py(getattr(p, 'on_failure', 'reject_row'))}, rejected=rejected"
    if isinstance(s, SelectColumnsStep):
        return f"df = rt.select_columns(df, {py(list(p.columns))})"
    if isinstance(s, RenameColumnsStep):
        return f"df = rt.rename_columns(df, {py(dict(p.mapping))})"
    if isinstance(s, RemoveDuplicatesStep):
        subset = py(list(p.subset)) if p.subset is not None else "None"
        return f"df = rt.remove_duplicates(df, {subset}, {py(p.keep)})"
    if isinstance(s, HandleMissingStep):
        cols = py(list(p.columns))
        if p.strategy == "drop_row":
            return f"df = rt.drop_missing(df, {cols})"
        if p.strategy == "fill_constant":
            values = ", ".join(f"{py(c)}: {_lit(p.value, before[c].type)}" for c in p.columns)
            return f"df = rt.fill_constant(df, {cols}, {{{values}}})"
        return f"df = rt.fill_statistic(df, {cols}, {py(p.strategy.removeprefix('fill_'))})"
    if isinstance(s, CastTypesStep):
        casts = [(c, before[c].type, t) for c, t in p.casts.items()]
        return (
            f"df = rt.cast_types(df, {py(casts)}, on_error={py(p.on_error)}, step={py(s.id)}, "
            "rejected=rejected)"
        )
    if isinstance(s, TrimWhitespaceStep):
        return f"df = rt.trim_whitespace(df, {py(list(p.columns))})"
    if isinstance(s, FilterRowsStep):
        conds = []
        for c in p.conditions:
            t = before[c.column].type
            if c.operator in {"is_null", "not_null"}:
                value = "None"
            elif isinstance(c.value, list):
                value = "[" + ", ".join(_raw(v, t) for v in c.value) + "]"
            else:
                value = _raw(c.value, t)
            conds.append(f"({py(c.column)}, {py(c.operator)}, {value})")
        return f"df = rt.filter_rows(df, [{', '.join(conds)}], {py(p.combine)})"
    if isinstance(s, ValidateNotNullStep):
        return f"df = rt.validate_not_null(df, {py(list(p.columns))}, {fail})"
    if isinstance(s, ValidateRangeStep):
        t = before[p.column].type
        low = "None" if p.min is None else _raw(p.min, t)
        high = "None" if p.max is None else _raw(p.max, t)
        return (
            f"df = rt.validate_range(df, {py(p.column)}, {low}, {high}, {py(p.inclusive)}, {fail})"
        )
    if isinstance(s, ValidateUniqueStep):
        return f"df = rt.validate_unique(df, {py(list(p.columns))}, {fail})"
    if isinstance(s, ValidateAllowedValuesStep):
        t = before[p.column].type
        values = "[" + ", ".join(_raw(v, t) for v in p.values) + "]"
        return f"df = rt.validate_allowed_values(df, {py(p.column)}, {values}, {fail})"
    raise AssertionError(f"unhandled operation {s.op}")  # pragma: no cover


def generate(spec: PipelineSpec, analysis: Analysis, prov: Provenance) -> dict[str, str]:
    options = spec.source.options if isinstance(spec.source, CsvSource) else None
    lines = [
        prov.python_header("pyspark"),
        "# COMPILE-ONLY target: not execution-tested by DataPilot. Validate on your cluster.",
        "from __future__ import annotations",
        "",
        "import argparse",
        "import json",
        "import os",
        "import sys",
        "",
        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # bundled runtime",
        "import datapilot_spark_runtime as rt  # noqa: E402",
        "",
        f"PIPELINE = {py(spec.metadata.name)}",
        f"SPEC_SHA256 = {py(prov.spec_hash)}",
        f"REVIEW_REQUIRED = {py(prov.requires_review)}",
        f"INPUT_SCHEMA = {py(analysis.input_columns)}",
        f"OUTPUT_COLUMNS = {py(list(analysis.output_columns))}",
        f"FAILURE_POLICY = {py(effective(spec.quality).runtime_literal())}",
        f"WRITE_REJECTED = {py(spec.quality.rejected_rows_output)}",
        "",
        "",
        "def run(input_path: str, output_path: str, rejected_path: str | None = None) -> dict:",
        "    rt.guard_review(REVIEW_REQUIRED)",
        "    spark = rt.session()",
        "    rejected = rt.Rejected()",
        "    removed = {'rows_filtered': 0, 'rows_deduplicated': 0}",
        "    df, total = rt.read_input(",
        f"        spark, input_path, INPUT_SCHEMA, delimiter={py(options.delimiter if options else ',')},",
        f"        header={py(options.header if options else True)}, "
        f"encoding={py(options.encoding if options else 'utf-8')}, rejected=rejected,",
        "    )",
    ]
    for ctx in analysis.steps:
        lines.append(f"    # step {ctx.index + 1}: {ctx.step.id} ({ctx.step.op})")
        kind = removal_kind(ctx.step)
        if kind:
            lines.append("    before = df.count()")
        lines.append(f"    {_step(ctx.step, ctx.before)}")
        if kind:
            lines.append(f"    removed[{py(kind)}] += before - df.count()")
    lines += [
        "    written = df.count()",
        "    outcome = rt.apply_failure_policy(spark, FAILURE_POLICY, total, rejected, written)",
        "    rt.write_output(df, OUTPUT_COLUMNS, output_path)",
        "    if rejected_path and WRITE_REJECTED:",
        "        rt.write_rejected(spark, rejected, rejected_path)",
        "    return {",
        "        'status': outcome['status'],",
        "        'failure_policy': outcome['failure_policy'],",
        "        'rows_read': total,",
        "        'rows_written': written,",
        "        'rows_rejected': outcome['rows_rejected'],",
        "        **removed,",
        "        'rejections': outcome['rejections'],",
        "        'warnings': outcome['warnings'],",
        "    }",
        "",
        "",
        "def main(argv: list[str] | None = None) -> int:",
        "    parser = argparse.ArgumentParser(description=f'DataPilot pipeline {PIPELINE} (Spark)')",
        "    parser.add_argument('--input', default=os.environ.get('DATAPILOT_INPUT'))",
        "    parser.add_argument('--output', default=os.environ.get('DATAPILOT_OUTPUT'))",
        "    parser.add_argument('--rejected', default=os.environ.get('DATAPILOT_REJECTED'))",
        "    args = parser.parse_args(argv)",
        "    if not args.input or not args.output:",
        "        parser.error('--input and --output (or DATAPILOT_INPUT / DATAPILOT_OUTPUT) are required')",
        "    try:",
        "        summary = run(args.input, args.output, args.rejected)",
        "    except rt.PipelineFailure as exc:",
        "        failure = {'status': 'failed', 'step': exc.step, 'reason': exc.reason}",
        "        print(json.dumps({**failure, **exc.details}), file=sys.stderr)",
        "        return 2",
        "    print(json.dumps(summary))",
        "    return 0",
        "",
        "",
        "if __name__ == '__main__':",
        "    sys.exit(main())",
        "",
    ]
    return {"pipeline_spark.py": "\n".join(lines), "datapilot_spark_runtime.py": runtime_source()}
