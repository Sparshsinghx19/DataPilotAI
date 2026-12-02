"""Compiler entry point: authorised immutable spec -> target files + portable package.

Pure and deterministic: no database, network, storage, clock or LLM. The same spec, target and
compiler version always produce byte-identical files and package.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.compiler.analysis import CAPABILITIES, COMPILER_VERSION, Analysis, Issue, Target, analyze
from app.compiler.render import Provenance
from app.compiler.targets import pandas_target, pyspark_target, sql_target, yaml_target
from app.pipelines.quality import describe, effective
from app.pipelines.spec import CsvSource, PipelineSpec, PostgresOutput

Generator = Callable[[PipelineSpec, Analysis, Provenance], dict[str, str]]
GENERATORS: dict[str, Generator] = {
    "pandas": pandas_target.generate,
    "sql": sql_target.generate,
    "pyspark": pyspark_target.generate,
    "yaml": yaml_target.generate,
}
LANGUAGES = {
    ".py": "python",
    ".sql": "sql",
    ".yaml": "yaml",
    ".json": "json",
    ".md": "markdown",
    ".txt": "text",
}
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


class CompileError(Exception):
    def __init__(self, issues: list[Issue]) -> None:
        super().__init__("; ".join(i.message for i in issues))
        self.issues = issues


@dataclass
class CompileOutput:
    target: str
    status: str  # "compiled" | "review_required"
    files: dict[str, str]  # code files shown in previews
    package_files: dict[str, str]  # everything in the zip (code + provenance + docs)
    warnings: list[str]
    manifest: dict[str, Any]
    package: bytes = field(repr=False)

    @property
    def package_sha256(self) -> str:
        return hashlib.sha256(self.package).hexdigest()


def compile_spec(spec: PipelineSpec, target: Target, prov: Provenance) -> CompileOutput:
    if target not in GENERATORS:
        raise CompileError([Issue("unknown_target", "target", f"Unknown target '{target}'.")])
    analysis = analyze(spec, target)
    if analysis.errors:
        raise CompileError(analysis.errors)
    files = GENERATORS[target](spec, analysis, prov)
    warnings = _warnings(spec, target, prov)
    info = CAPABILITIES["targets"][target]
    manifest: dict[str, Any] = {
        "format": "datapilot.artifact.v1",
        "compiler_version": COMPILER_VERSION,
        "target": target,
        "target_label": info["label"],
        "runtime": info["runtime"],
        "verification": info["verification"],
        "pipeline_id": prov.pipeline_id,
        "pipeline_name": spec.metadata.name,
        "version": prov.version,
        "spec_version": spec.spec_version,
        "spec_sha256": prov.spec_hash,
        "source": _source(spec),
        "review": {
            "requires_review": prov.requires_review,
            "runnable_release": "blocked" if prov.requires_review else "allowed",
            "approved": False,  # approval is recorded at execution time (M6), never here
        },
        "failure_policy": effective(spec.quality).runtime_literal(),
        "bindings": _bindings(spec, target),
        "dependencies": _dependencies(spec, target),
        "files": [
            {"path": p, "sha256": hashlib.sha256(c.encode()).hexdigest(), "bytes": len(c.encode())}
            for p, c in sorted(files.items())
        ],
        "warnings": warnings,
    }
    package_files = dict(files)
    package_files["spec.json"] = spec.canonical_json()
    package_files["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    package_files["README.md"] = _readme(spec, target, prov, manifest)
    if manifest["dependencies"] and target in {"pandas", "pyspark"}:
        package_files["requirements.txt"] = "\n".join(manifest["dependencies"]) + "\n"
    root = f"{spec.metadata.name}-v{prov.version}-{target}"
    package = _zip({f"{root}/{name}": text for name, text in package_files.items()})
    return CompileOutput(
        target=target,
        status="review_required" if prov.requires_review else "compiled",
        files=files,
        package_files=package_files,
        warnings=warnings,
        manifest=manifest,
        package=package,
    )


def _zip(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, entries[name].encode("utf-8"), compresslevel=9)
    return buffer.getvalue()


def _source(spec: PipelineSpec) -> dict[str, Any]:
    if isinstance(spec.source, CsvSource):
        # The dataset id is provenance only: the package never contains a storage location.
        return {"kind": "dataset", "dataset_id": spec.source.dataset_id, "binding_required": True}
    return {
        "kind": "schema_only",
        "schema_name": spec.source.schema_name,
        "origin": spec.source.origin,
        "binding_required": True,
    }


def _bindings(spec: PipelineSpec, target: str) -> dict[str, Any]:
    columns = [c.name for c in spec.schema_.columns]
    bindings: dict[str, Any] = {
        "input": {
            "description": "CSV with exactly these columns, in this order: " + ", ".join(columns),
            "env": "DATAPILOT_INPUT",
        },
        "rejected": {"env": "DATAPILOT_REJECTED", "enabled": spec.quality.rejected_rows_output},
    }
    if isinstance(spec.output, PostgresOutput):
        env = "DATAPILOT_CONNECTION_" + spec.output.connection_id.upper().replace("-", "_")
        bindings["output"] = {
            "destination": "postgres",
            "connection_id": spec.output.connection_id,
            "table": f"{spec.output.schema_name}.{spec.output.table}",
            "mode": spec.output.mode,
            "credentials": f"environment variable {env} (SQLAlchemy URL) for pandas; for sql, "
            "run the script on that database",
        }
    else:
        bindings["output"] = {
            "destination": "managed_dataset",
            "dataset_name": spec.output.dataset_name,
            "env": "DATAPILOT_OUTPUT",
        }
    if target == "sql":
        bindings["input"]["table"] = "dp_input (created by load_input.sql)"
    return bindings


def _dependencies(spec: PipelineSpec, target: str) -> list[str]:
    if target == "pandas":
        deps = ["pandas>=2.2,<4"]
        if isinstance(spec.output, PostgresOutput):
            deps += ["sqlalchemy>=2.0,<3", "psycopg[binary]>=3.1,<4"]
        return deps
    if target == "pyspark":
        return ["pyspark>=3.5,<5"]
    if target == "sql":
        return ["PostgreSQL >= 15", "psql client"]
    return []


def _warnings(spec: PipelineSpec, target: str, prov: Provenance) -> list[str]:
    warnings: list[str] = []
    if prov.requires_review:
        warnings.append(
            "REVIEW REQUIRED: a revision removed or weakened a policy-backed step. This artifact "
            "is not approved for execution; the runnable package is blocked until review."
        )
    if not isinstance(spec.source, CsvSource):
        warnings.append(
            "Schema-only plan: the input must be bound to data that matches the declared schema. "
            "No DataPilot dataset backs this plan, so DataPilot itself cannot run it."
        )
    if target == "pyspark":
        warnings.append(
            "Compile-only target: not executed against Spark by DataPilot. Validate on your "
            "cluster before production use. Output is a directory of CSV part files."
        )
    if target == "sql":
        warnings.append(
            "dp_output has no row order; export with ORDER BY. Rejected records are jsonb."
        )
    if target == "yaml":
        warnings.append("Declarative definition only: it needs a DataPilot-compatible runner.")
    warnings.append(
        "Text formatting of floating-point values is engine-specific; values are equal."
    )
    warnings.append(
        "Policy compliance is not verified by compilation (M5). Validation proves structure only."
    )
    return warnings


def _readme(spec: PipelineSpec, target: str, prov: Provenance, manifest: dict[str, Any]) -> str:
    run = {
        "pandas": [
            "pip install -r requirements.txt",
            "python pipeline.py --input input.csv --output output.csv --rejected rejected.csv",
            "# or set DATAPILOT_INPUT / DATAPILOT_OUTPUT / DATAPILOT_REJECTED",
        ],
        "sql": [
            'psql "$DATABASE_URL" -f load_input.sql < input.csv',
            'psql "$DATABASE_URL" -f pipeline.sql',
            "# results: dp_output (or the registered destination table) and dp_rejected",
        ],
        "pyspark": [
            "pip install -r requirements.txt   # or use your cluster's Spark >= 3.5",
            "spark-submit --py-files datapilot_spark_runtime.py pipeline_spark.py "
            "--input input.csv --output out_dir --rejected rejected_dir",
        ],
        "yaml": ["# Feed pipeline.yaml to a DataPilot-compatible runner (M6 worker)."],
    }[target]
    review = (
        "REVIEW REQUIRED (not approved)"
        if prov.requires_review
        else "no review flag; approval happens at execution (M6)"
    )
    lines = [
        f"# {spec.metadata.name} (version {prov.version}) - {manifest['target_label']}",
        "",
        f"Generated by the DataPilot compiler {prov.compiler_version}. Do not edit; change "
        "the plan and recompile.",
        "",
        f"- Spec sha256: `{prov.spec_hash}` (sha256 of `spec.json`)",
        f"- Verification: {manifest['verification']}",
        f"- Review status: {review}",
        f"- Source: {manifest['source']['kind']}",
        "",
        "## Run",
        "",
        "```sh",
        *run,
        "```",
        "",
        "Exit code 2 (pandas/pyspark) or a raised exception (sql) means a `fail_pipeline` step, "
        "the pipeline failure policy or malformed input stopped the run; nothing is written.",
        "",
        "## Data quality and failure policy",
        "",
        f"- Policy: {describe(spec.quality)}",
        "- Rejected records are removed from the output and written to the rejected output with "
        "input row, step, affected column, reason, the record at that step and the original "
        "record. Filtering and deduplication are reported separately and are not rejections.",
        "- The run summary has `status` (`succeeded` or `succeeded_with_warnings`), counts and "
        "machine-readable `warnings` (sql: `NOTICE: datapilot_summary {json}`).",
        "- Thresholds: exceeded when `rows_rejected * 10000 > rows_read * basis_points`, using "
        "the actual input row count of each run.",
        "",
        "## Bindings",
        "",
        "```json",
        json.dumps(manifest["bindings"], indent=2, sort_keys=True),
        "```",
        "",
        "## Semantics",
        "",
        "Null tokens, strict parsing, null handling, deduplication order and failure policies "
        "follow the DataPilot compiler semantics (docs/compiler.md). No credentials, internal "
        "paths or DataPilot connectivity are needed.",
        "",
        "## Warnings and limitations",
        "",
        *[f"- {w}" for w in manifest["warnings"]],
        "",
    ]
    return "\n".join(lines)
