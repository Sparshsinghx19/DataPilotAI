"""pandas target: ``pipeline.py`` (generated, literal-only calls) + ``datapilot_runtime.py``.

Only identifiers matching the spec's patterns and Python literals produced by ``repr`` reach the
generated source; free text (descriptions, requirements, citations) is never embedded in code.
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


def runtime_source() -> str:
    return resources.files("app.compiler.runtime").joinpath("pandas_runtime.py").read_text("utf-8")


def _lit(value: Any, type_: str) -> str:
    if value is None:
        return "None"
    if type_ in {"date", "timestamp", "decimal"}:
        return f"rt.literal({py(value)}, {py(type_)})"
    if type_ == "float" and not isinstance(value, bool):
        return py(float(value))
    return py(value)


def _step(ctx_step: Any, before: dict[str, Any]) -> list[str]:
    s = ctx_step
    p = s.params
    fail = f"step={py(s.id)}, on_failure={py(getattr(p, 'on_failure', 'reject_row'))}, rejected=rejected"
    if isinstance(s, SelectColumnsStep):
        return [f"df = rt.select_columns(df, {py(list(p.columns))})"]
    if isinstance(s, RenameColumnsStep):
        return [f"df = rt.rename_columns(df, {py(dict(p.mapping))})"]
    if isinstance(s, RemoveDuplicatesStep):
        subset = py(list(p.subset)) if p.subset is not None else "None"
        return [f"df = rt.remove_duplicates(df, {subset}, {py(p.keep)})"]
    if isinstance(s, HandleMissingStep):
        cols = py(list(p.columns))
        if p.strategy == "drop_row":
            return [f"df = rt.drop_missing(df, {cols})"]
        if p.strategy == "fill_constant":
            values = ", ".join(f"{py(c)}: {_lit(p.value, before[c].type)}" for c in p.columns)
            return [f"df = rt.fill_constant(df, {cols}, {{{values}}})"]
        statistic = p.strategy.removeprefix("fill_")
        return [f"df = rt.fill_statistic(df, {cols}, {py(statistic)})"]
    if isinstance(s, CastTypesStep):
        casts = [(c, before[c].type, t) for c, t in p.casts.items()]
        return [
            f"df = rt.cast_types(df, {py(casts)}, on_error={py(p.on_error)}, step={py(s.id)}, "
            "rejected=rejected)"
        ]
    if isinstance(s, TrimWhitespaceStep):
        return [f"df = rt.trim_whitespace(df, {py(list(p.columns))})"]
    if isinstance(s, FilterRowsStep):
        conds = []
        for c in p.conditions:
            ctype = before[c.column].type
            if c.operator in {"is_null", "not_null"}:
                value = "None"
            elif isinstance(c.value, list):
                value = "[" + ", ".join(_lit(v, ctype) for v in c.value) + "]"
            else:
                value = _lit(c.value, ctype)
            conds.append(f"({py(c.column)}, {py(c.operator)}, {value})")
        return [f"df = rt.filter_rows(df, [{', '.join(conds)}], {py(p.combine)})"]
    if isinstance(s, ValidateNotNullStep):
        return [f"df = rt.validate_not_null(df, {py(list(p.columns))}, {fail})"]
    if isinstance(s, ValidateRangeStep):
        ctype = before[p.column].type
        return [
            f"df = rt.validate_range(df, {py(p.column)}, {_lit(p.min, ctype)}, "
            f"{_lit(p.max, ctype)}, {py(p.inclusive)}, {fail})"
        ]
    if isinstance(s, ValidateUniqueStep):
        return [f"df = rt.validate_unique(df, {py(list(p.columns))}, {fail})"]
    if isinstance(s, ValidateAllowedValuesStep):
        ctype = before[p.column].type
        values = "[" + ", ".join(_lit(v, ctype) for v in p.values) + "]"
        return [f"df = rt.validate_allowed_values(df, {py(p.column)}, {values}, {fail})"]
    raise AssertionError(f"unhandled operation {s.op}")  # pragma: no cover - union is closed


def generate(spec: PipelineSpec, analysis: Analysis, prov: Provenance) -> dict[str, str]:
    options = spec.source.options if isinstance(spec.source, CsvSource) else None
    delimiter = options.delimiter if options else ","
    header = options.header if options else True
    encoding = options.encoding if options else "utf-8"
    out_cols = list(analysis.output_columns)
    out_types = [s.type for s in analysis.output_columns.values()]
    lines = [
        prov.python_header("pandas"),
        "from __future__ import annotations",
        "",
        "import argparse",
        "import json",
        "import os",
        "import sys",
        "",
        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # bundled runtime",
        "import datapilot_runtime as rt  # noqa: E402",
        "",
        f"PIPELINE = {py(spec.metadata.name)}",
        f"SPEC_SHA256 = {py(prov.spec_hash)}",
        f"COMPILER_VERSION = {py(prov.compiler_version)}",
        f"REVIEW_REQUIRED = {py(prov.requires_review)}",
        f"INPUT_SCHEMA = {py(analysis.input_columns)}",
        f"OUTPUT_COLUMNS = {py(out_cols)}",
        f"OUTPUT_TYPES = {py(out_types)}",
        f"FAILURE_POLICY = {py(effective(spec.quality).runtime_literal())}",
        f"WRITE_REJECTED = {py(spec.quality.rejected_rows_output)}",
        "",
        "",
        "def run(input_path: str, output_path: str | None, rejected_path: str | None = None) -> dict:",
        "    rt.guard_review(REVIEW_REQUIRED)",
        "    rejected = rt.Rejected()",
        "    removed = {'rows_filtered': 0, 'rows_deduplicated': 0}",
        "    df, total = rt.read_input(",
        f"        input_path, INPUT_SCHEMA, delimiter={py(delimiter)}, header={py(header)},",
        f"        encoding={py(encoding)}, rejected=rejected,",
        "    )",
    ]
    for ctx in analysis.steps:
        lines.append(f"    # step {ctx.index + 1}: {ctx.step.id} ({ctx.step.op})")
        kind = removal_kind(ctx.step)
        if kind:
            lines.append("    before = len(df)")
        lines.extend(f"    {line}" for line in _step(ctx.step, ctx.before))
        if kind:
            lines.append(f"    removed[{py(kind)}] += before - len(df)")
    lines += [
        "    outcome = rt.apply_failure_policy(FAILURE_POLICY, total, rejected, len(df))",
    ]
    if isinstance(spec.output, PostgresOutput):
        env = "DATAPILOT_CONNECTION_" + spec.output.connection_id.upper().replace("-", "_")
        lines += [
            "    rt.write_postgres(",
            "        df, OUTPUT_COLUMNS, OUTPUT_TYPES,",
            f"        connection_env={py(env)}, schema={py(spec.output.schema_name)},",
            f"        table={py(spec.output.table)}, mode={py(spec.output.mode)},",
            "    )",
        ]
    else:
        lines += [
            "    if output_path is None:",
            "        raise rt.PipelineFailure('output', 'an output path is required')",
            "    rt.write_output(df, OUTPUT_COLUMNS, output_path)",
        ]
    lines += [
        "    if rejected_path and WRITE_REJECTED:",
        "        originals = rt.original_records(",
        f"            input_path, INPUT_SCHEMA, delimiter={py(delimiter)}, header={py(header)},",
        f"            encoding={py(encoding)}, rows={{r[0] for r in rejected.rows}},",
        "        )",
        "        rt.write_rejected(rejected, rejected_path, originals)",
    ]
    lines += [
        "    return {",
        "        'status': outcome['status'],",
        "        'failure_policy': outcome['failure_policy'],",
        "        'rows_read': total,",
        "        'rows_written': len(df),",
        "        'rows_rejected': len(rejected),",
        "        **removed,",
        "        'rejections': outcome['rejections'],",
        "        'warnings': outcome['warnings'],",
        "    }",
        "",
        "",
        "def main(argv: list[str] | None = None) -> int:",
        "    parser = argparse.ArgumentParser(description=f'DataPilot pipeline {PIPELINE}')",
        "    parser.add_argument('--input', default=os.environ.get('DATAPILOT_INPUT'))",
        "    parser.add_argument('--output', default=os.environ.get('DATAPILOT_OUTPUT'))",
        "    parser.add_argument('--rejected', default=os.environ.get('DATAPILOT_REJECTED'))",
        "    args = parser.parse_args(argv)",
        "    if not args.input:",
        "        parser.error('--input (or DATAPILOT_INPUT) is required')",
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
    return {"pipeline.py": "\n".join(lines), "datapilot_runtime.py": runtime_source()}
