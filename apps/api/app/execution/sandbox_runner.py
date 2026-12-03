"""DataPilot sandbox entrypoint (runs inside the runner container, docs/execution.md).

Protocol: a tar stream on stdin holds exactly ``pipeline.py``, ``datapilot_runtime.py`` and one to
32 ``inputs/<name>.csv`` files (regular files only; anything else is refused). Each input is run
through the compiler-generated pipeline in its own directory; a tar stream on stdout returns
``outputs/<name>/result.json`` plus ``output.csv`` / ``rejected.csv`` when produced. Nothing here
interprets user text: the files were generated and hash-verified by the worker before streaming.
Limits come from fixed environment variables set by the worker, never from the request.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from typing import NoReturn

WORK = os.environ.get("DATAPILOT_WORK", "/work")
RUNNER_VERSION = 1
ALLOWED = re.compile(r"^(pipeline\.py|datapilot_runtime\.py|inputs/[a-z0-9_]{1,40}\.csv)$")
MAX_INPUT = int(os.environ.get("DATAPILOT_MAX_INPUT_BYTES", str(64 * 1024 * 1024)))
MAX_OUTPUT = int(os.environ.get("DATAPILOT_MAX_OUTPUT_BYTES", str(64 * 1024 * 1024)))
TIMEOUT = int(os.environ.get("DATAPILOT_RUN_TIMEOUT_SECONDS", "300"))
TAIL = 4000


def fail(code: str, message: str) -> NoReturn:
    sys.stderr.write(json.dumps({"runner_error": code, "message": message}) + "\n")
    sys.exit(3)


def receive() -> list[str]:
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        fail("input_too_large", "the execution bundle exceeds the input limit")
    names: list[str] = []
    try:
        archive = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")  # noqa: SIM115
    except tarfile.TarError:
        fail("bad_bundle", "the execution bundle is not a tar archive")
    with archive:
        for member in archive.getmembers():
            if member.isdir() and member.name == "inputs":
                continue
            if not member.isreg() or not ALLOWED.match(member.name) or member.name in names:
                fail("unexpected_member", "the execution bundle contains an unexpected entry")
            source = archive.extractfile(member)
            if source is None:
                fail("unexpected_member", "unreadable bundle entry")
            target = os.path.join(WORK, member.name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(source.read())
            names.append(member.name)
    if "pipeline.py" not in names or "datapilot_runtime.py" not in names:
        fail("bad_bundle", "pipeline files are missing")
    inputs = sorted(n[len("inputs/") : -len(".csv")] for n in names if n.startswith("inputs/"))
    if not 1 <= len(inputs) <= 32:
        fail("bad_bundle", "between 1 and 32 inputs are required")
    return inputs


def run_one(name: str, deadline: float) -> dict[str, object]:
    out = os.path.join(WORK, "outputs", name)
    os.makedirs(out)
    started = time.monotonic()
    remaining = max(1.0, deadline - started)
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, verified generated code
            [
                sys.executable,
                "-I",
                "-B",
                os.path.join(WORK, "pipeline.py"),
                "--input",
                os.path.join(WORK, "inputs", f"{name}.csv"),
                "--output",
                os.path.join(out, "output.csv"),
                "--rejected",
                os.path.join(out, "rejected.csv"),
            ],
            cwd=out,
            env=_child_env(),
            capture_output=True,
            timeout=remaining,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "timed_out": True, "duration_ms": _ms(started)}
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    result: dict[str, object] = {
        "exit_code": proc.returncode,
        "timed_out": False,
        "duration_ms": _ms(started),
        "summary": None,
        "failure": None,
        "stderr_tail": stderr[-TAIL:] if proc.returncode not in (0, 2) else "",
    }
    if proc.returncode == 0:
        result["summary"] = _last_json(stdout)
    elif proc.returncode == 2:
        result["failure"] = _last_json(stderr)
    return result


def _child_env() -> dict[str, str]:
    env = {"PYTHONIOENCODING": "utf-8", "HOME": WORK, "PATH": "/usr/local/bin:/usr/bin"}
    if os.name == "nt":  # process sandbox on Windows (tests only): Python needs SYSTEMROOT
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return env


def _last_json(text: str) -> object:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    if not lines:
        return None
    try:
        return json.loads(lines[-1])
    except ValueError:
        return None


def _ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000, 1)


def send(inputs: list[str], results: dict[str, dict[str, object]]) -> None:
    buffer = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=buffer, mode="w:") as archive:
        for name in inputs:
            result = results[name]
            for filename in ("output.csv", "rejected.csv"):
                path = os.path.join(WORK, "outputs", name, filename)
                if not os.path.isfile(path) or os.path.islink(path):
                    continue
                size = os.path.getsize(path)
                total += size
                if total > MAX_OUTPUT:
                    result["output_too_large"] = True
                    continue
                archive.add(path, arcname=f"outputs/{name}/{filename}", recursive=False)
            data = json.dumps({**result, "runner_version": RUNNER_VERSION}).encode()
            info = tarfile.TarInfo(f"outputs/{name}/result.json")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    sys.stdout.buffer.write(buffer.getvalue())
    sys.stdout.buffer.flush()


def main() -> None:
    inputs = receive()
    deadline = time.monotonic() + TIMEOUT
    results = {name: run_one(name, deadline) for name in inputs}
    send(inputs, results)


if __name__ == "__main__":
    main()
