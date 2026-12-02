"""Executes generated pandas packages in-process (and via the CLI) on synthetic fixtures."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from app.compiler.core import CompileOutput, compile_spec
from app.pipelines.spec import PipelineSpec
from tests.compiler.fixtures import provenance


def write_package(output: CompileOutput, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in output.package_files.items():
        (directory / name).write_text(text, encoding="utf-8")


def run_pandas(
    spec: PipelineSpec, csv_text: str, tmp: Path, *, encoding: str = "utf-8", **prov: Any
) -> dict[str, Any]:
    """Compile to pandas, load the generated pipeline module and call run()."""
    output = compile_spec(spec, "pandas", provenance(**prov))
    pkg = tmp / f"pkg_{uuid.uuid4().hex[:8]}"
    write_package(output, pkg)
    (pkg / "in.csv").write_bytes(csv_text.encode(encoding))
    module_name = f"dp_pipeline_{uuid.uuid4().hex}"
    loader = importlib.util.spec_from_file_location(module_name, pkg / "pipeline.py")
    assert loader is not None
    assert loader.loader is not None
    sys.path.insert(0, str(pkg))
    sys.modules.pop("datapilot_runtime", None)
    try:
        module = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(module)
        failure = None
        summary = None
        failure_details: dict[str, Any] = {}
        try:
            summary = module.run(str(pkg / "in.csv"), str(pkg / "out.csv"), str(pkg / "rej.csv"))
        except module.rt.PipelineFailure as exc:
            failure = (exc.step, exc.reason)
            failure_details = exc.details
    finally:
        sys.path.remove(str(pkg))
    return {
        "summary": summary,
        "failure": failure,
        "output": _read(pkg / "out.csv"),
        "rejected": [
            {
                **r,
                "record": json.loads(r["record"]),
                "original_record": json.loads(r["original_record"]),
            }
            for r in _read(pkg / "rej.csv")
        ],
        "details": failure_details,
        "dir": pkg,
    }


def _read(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))


def run_cli(
    pkg: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - our own generated package, fixed argv
        [sys.executable, "-I", str(pkg / "pipeline.py"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=pkg,
        check=False,
    )
