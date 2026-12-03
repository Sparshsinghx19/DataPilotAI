"""Sandboxes that run compiler-generated pipeline code (docs/execution.md §Security).

Every execution of generated code (M6 managed runs and M5 synthetic tests) goes through a
``Sandbox``. The caller hands over verified file *contents* and input bytes; the sandbox streams
them into the runner as a tar on stdin and reads results back as a tar on stdout. No host path
is ever mounted, so the runner cannot read or modify the original dataset, host files or
secrets, and nothing it writes outlives the container.

* ``DockerSandbox`` — the isolation boundary: the versioned runner image
  (``infra/runner/Dockerfile``), non-root, all capabilities dropped, no-new-privileges, read-only
  root filesystem, size-limited tmpfs work area, no network, CPU/memory/PID/file limits, no
  Docker socket, no host namespaces, ``--pull never``, a minimal fixed environment, hard
  timeout, kill on cancellation and removal afterwards.
* ``ProcessSandbox`` — the same runner protocol in a local subprocess, for unit tests and
  machines without Docker. Not a security boundary; production configuration refuses it.

Limits and image come from ``Settings`` only, never from a request.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings
from app.execution import sandbox_runner

logger = logging.getLogger(__name__)

RUNNER_VERSION = sandbox_runner.RUNNER_VERSION
INPUT_NAME = re.compile(r"^[a-z0-9_]{1,40}$")
_RESULT_MEMBER = re.compile(r"^outputs/([a-z0-9_]{1,40})/(result\.json|output\.csv|rejected\.csv)$")
_LABEL = re.compile(r"^[a-z0-9-]{1,48}$")
CODE_FILES = ("pipeline.py", "datapilot_runtime.py")


class SandboxUnavailable(RuntimeError):
    """The sandbox cannot run now (Docker down, image missing). Transient: never a verdict."""


@dataclass(frozen=True)
class Limits:
    timeout_seconds: int
    memory_mb: int
    cpus: float
    pids: int
    tmpfs_mb: int
    max_input_bytes: int
    max_output_bytes: int

    @classmethod
    def from_settings(cls, settings: Settings, *, timeout: int | None = None) -> Limits:
        return cls(
            timeout_seconds=timeout or settings.execution_timeout_seconds,
            memory_mb=settings.execution_memory_mb,
            cpus=settings.execution_cpus,
            pids=settings.execution_pids_limit,
            tmpfs_mb=settings.execution_tmpfs_mb,
            max_input_bytes=settings.execution_max_input_bytes,
            max_output_bytes=settings.execution_max_output_bytes,
        )

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class InputResult:
    exit_code: int | None = None
    timed_out: bool = False
    duration_ms: float = 0.0
    summary: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    stderr_tail: str = ""
    output: bytes | None = None
    rejected: bytes | None = None
    output_too_large: bool = False


@dataclass
class SandboxRun:
    results: dict[str, InputResult] = field(default_factory=dict)
    exit_code: int | None = None
    oom_killed: bool = False
    timed_out: bool = False
    cancelled: bool = False
    runner_error: str | None = None
    duration_ms: float = 0.0
    image_id: str | None = None


class Sandbox(Protocol):
    name: str
    isolation: str  # "container" | "process"

    def check(self) -> str | None:
        """None when runs can start; otherwise a user-safe reason."""
        ...

    def run(
        self,
        files: dict[str, str],
        inputs: dict[str, bytes],
        *,
        limits: Limits,
        label: str,
        kind: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> SandboxRun: ...


def build_bundle(files: dict[str, str], inputs: dict[str, bytes], max_bytes: int) -> bytes:
    """The runner's stdin: exactly the two code files and named CSV inputs."""
    if set(files) != set(CODE_FILES):
        raise ValueError("a bundle carries exactly pipeline.py and datapilot_runtime.py")
    if not 1 <= len(inputs) <= 32 or not all(INPUT_NAME.fullmatch(n) for n in inputs):
        raise ValueError("invalid input names")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:", format=tarfile.USTAR_FORMAT) as archive:
        members = [(n, files[n].encode("utf-8")) for n in CODE_FILES]
        members += [(f"inputs/{n}.csv", data) for n, data in sorted(inputs.items())]
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o444
            archive.addfile(info, io.BytesIO(data))
    data = buffer.getvalue()
    if len(data) > max_bytes:
        raise ValueError("the execution bundle exceeds the input limit")
    return data


def parse_results(data: bytes, names: list[str], max_output_bytes: int) -> dict[str, InputResult]:
    """Read the runner's stdout tar. Only regular files at the expected paths are accepted;
    anything else (links, traversal, unknown names, oversize) is ignored or rejected."""
    results = {n: InputResult() for n in names}
    if not data:
        return results
    budget = max_output_bytes + 1024 * 1024
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:")  # noqa: SIM115 - closed below
    except tarfile.TarError as exc:
        raise ValueError("the sandbox returned an unreadable result") from exc
    with archive:
        for member in archive.getmembers():
            match = _RESULT_MEMBER.fullmatch(member.name)
            if not member.isreg() or not match or match.group(1) not in results:
                raise ValueError("the sandbox returned an unexpected result entry")
            budget -= member.size
            if budget < 0:
                raise ValueError("the sandbox result exceeds the output limit")
            handle = archive.extractfile(member)
            content = handle.read() if handle else b""
            target = results[match.group(1)]
            if match.group(2) == "result.json":
                doc = json.loads(content.decode("utf-8"))
                target.exit_code = doc.get("exit_code")
                target.timed_out = bool(doc.get("timed_out"))
                target.duration_ms = float(doc.get("duration_ms") or 0)
                target.summary = (
                    doc.get("summary") if isinstance(doc.get("summary"), dict) else None
                )
                target.failure = (
                    doc.get("failure") if isinstance(doc.get("failure"), dict) else None
                )
                target.stderr_tail = str(doc.get("stderr_tail") or "")[-4000:]
                target.output_too_large = bool(doc.get("output_too_large"))
            elif match.group(2) == "output.csv":
                target.output = content
            else:
                target.rejected = content
    return results


def _runner_error(stderr: bytes) -> str | None:
    for line in reversed(stderr.decode("utf-8", "replace").strip().splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and doc.get("runner_error"):
            return f"{doc['runner_error']}: {str(doc.get('message', ''))[:200]}"
    return None


def _communicate(
    proc: subprocess.Popen[bytes],
    bundle: bytes,
    *,
    deadline: float,
    cancelled: Callable[[], bool] | None,
    kill: Callable[[], None],
) -> tuple[bytes, bytes, bool, bool]:
    """Feed stdin and collect output, polling for cancellation and the hard deadline."""
    timed_out = was_cancelled = False
    payload: bytes | None = bundle
    while True:
        try:
            out, err = proc.communicate(input=payload, timeout=1.0)
            return out or b"", err or b"", timed_out, was_cancelled
        except subprocess.TimeoutExpired:
            payload = None
        if not (timed_out or was_cancelled):
            if cancelled is not None and cancelled():
                was_cancelled = True
                kill()
            elif time.monotonic() > deadline:
                timed_out = True
                kill()


class DockerSandbox:
    name = "docker"
    isolation = "container"

    def __init__(self, settings: Settings) -> None:
        self.docker = settings.execution_docker_bin
        self.image = settings.execution_runner_image
        self._checked: tuple[float, str | None, str | None] | None = None
        self._lock = threading.Lock()

    def _docker(self, *args: str, timeout: float = 20) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 - fixed argv built from settings, no shell
            [self.docker, *args], capture_output=True, timeout=timeout, check=False
        )

    def image_id(self) -> str | None:
        self.check()
        return self._checked[2] if self._checked else None

    def check(self) -> str | None:
        with self._lock:
            if self._checked and time.monotonic() - self._checked[0] < 30:
                return self._checked[1]
            reason, image_id = self._probe()
            self._checked = (time.monotonic(), reason, image_id)
            return reason

    def _probe(self) -> tuple[str | None, str | None]:
        try:
            proc = self._docker(
                "image",
                "inspect",
                "--format",
                '{{.Id}} {{index .Config.Labels "org.datapilot.runner-version"}}',
                self.image,
            )
        except (OSError, subprocess.SubprocessError):
            return "Docker is not available to the execution worker.", None
        if proc.returncode != 0:
            text = proc.stderr.decode("utf-8", "replace").lower()
            if "no such image" in text or "no such object" in text:
                return (
                    f"The runner image {self.image} is not installed (see docs/execution.md).",
                    None,
                )
            return "Docker is not available to the execution worker.", None
        parts = proc.stdout.decode().split()
        if len(parts) != 2 or parts[1] != str(RUNNER_VERSION):
            return (
                f"The runner image {self.image} is not runner version {RUNNER_VERSION}; "
                "rebuild it (docs/execution.md).",
                None,
            )
        return None, parts[0]

    def _argv(self, name: str, limits: Limits, label: str, kind: str) -> list[str]:
        memory = f"{limits.memory_mb}m"
        return [
            self.docker,
            "run",
            "-i",
            "--pull",
            "never",
            "--name",
            name,
            "--label",
            "org.datapilot.sandbox=1",
            "--label",
            f"org.datapilot.kind={kind}",
            "--label",
            f"org.datapilot.job={label}",
            "--network",
            "none",
            "--ipc",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "10001:10001",
            "--pids-limit",
            str(limits.pids),
            "--memory",
            memory,
            "--memory-swap",
            memory,
            "--cpus",
            str(limits.cpus),
            "--ulimit",
            "nofile=256:256",
            "--ulimit",
            "core=0:0",
            "--tmpfs",
            f"/work:rw,nosuid,nodev,size={limits.tmpfs_mb}m,mode=0700,uid=10001,gid=10001",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777",  # noqa: S108 - container tmpfs
            "--env",
            f"DATAPILOT_RUN_TIMEOUT_SECONDS={limits.timeout_seconds}",
            "--env",
            f"DATAPILOT_MAX_INPUT_BYTES={limits.max_input_bytes + 1024 * 1024}",
            "--env",
            f"DATAPILOT_MAX_OUTPUT_BYTES={limits.max_output_bytes}",
            self.image,
        ]

    def run(
        self,
        files: dict[str, str],
        inputs: dict[str, bytes],
        *,
        limits: Limits,
        label: str,
        kind: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> SandboxRun:
        if not _LABEL.fullmatch(label) or kind not in {"execution", "synthetic"}:
            raise ValueError("invalid sandbox label")
        reason = self.check()
        if reason:
            raise SandboxUnavailable(reason)
        bundle = build_bundle(files, inputs, limits.max_input_bytes + 1024 * 1024)
        name = f"dp-{kind[:4]}-{label}"[:63]
        started = time.monotonic()
        run = SandboxRun(image_id=self._checked[2] if self._checked else None)

        def kill() -> None:
            try:
                self._docker("kill", name, timeout=15)
            except (OSError, subprocess.SubprocessError):
                logger.warning("sandbox kill failed", extra={"container": name})

        try:
            proc = subprocess.Popen(  # noqa: S603 - fixed argv built from settings, no shell
                self._argv(name, limits, label, kind),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise SandboxUnavailable("Docker is not available to the execution worker.") from exc
        try:
            out, err, run.timed_out, run.cancelled = _communicate(
                proc,
                bundle,
                deadline=started + limits.timeout_seconds + 30,
                cancelled=cancelled,
                kill=kill,
            )
            run.exit_code = proc.returncode
            state = self._docker("inspect", "--format", "{{.State.OOMKilled}}", name)
            run.oom_killed = state.stdout.decode().strip() == "true"
            if run.exit_code == 125 and not out:
                # Docker itself refused to start the container (daemon, image, options).
                raise SandboxUnavailable("The runner container could not be started.")
            run.runner_error = _runner_error(err) if run.exit_code == 3 else None
            if run.exit_code == 0 and not (run.timed_out or run.cancelled):
                run.results = parse_results(out, sorted(inputs), limits.max_output_bytes)
        finally:
            if proc.poll() is None:
                kill()
                proc.wait(timeout=30)
            self.remove(name)
            run.duration_ms = round((time.monotonic() - started) * 1000, 1)
        return run

    def remove(self, name: str) -> None:
        try:
            self._docker("rm", "-f", name, timeout=30)
        except (OSError, subprocess.SubprocessError):
            logger.warning("sandbox removal failed", extra={"container": name})

    def list_sandboxes(self) -> list[dict[str, str]]:
        """Containers this deployment created (by label); nothing else is ever touched."""
        proc = self._docker(
            "ps",
            "-a",
            "--filter",
            "label=org.datapilot.sandbox=1",
            "--format",
            '{{.Names}}\t{{.Label "org.datapilot.kind"}}\t{{.Label "org.datapilot.job"}}'
            "\t{{.RunningFor}}",
        )
        rows = []
        for line in proc.stdout.decode().splitlines():
            parts = line.split("\t")
            if len(parts) == 4:
                rows.append({"name": parts[0], "kind": parts[1], "job": parts[2], "age": parts[3]})
        return rows


class ProcessSandbox:
    """Same protocol in a local subprocess (tests / no Docker). Not an isolation boundary."""

    name = "process"
    isolation = "process"

    def check(self) -> str | None:
        return None

    def image_id(self) -> str | None:
        return None

    def run(
        self,
        files: dict[str, str],
        inputs: dict[str, bytes],
        *,
        limits: Limits,
        label: str,
        kind: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> SandboxRun:
        bundle = build_bundle(files, inputs, limits.max_input_bytes + 1024 * 1024)
        started = time.monotonic()
        run = SandboxRun()
        with tempfile.TemporaryDirectory(prefix="dp-sandbox-") as work:
            env = {
                "DATAPILOT_WORK": work,
                "DATAPILOT_RUN_TIMEOUT_SECONDS": str(limits.timeout_seconds),
                "DATAPILOT_MAX_INPUT_BYTES": str(limits.max_input_bytes + 1024 * 1024),
                "DATAPILOT_MAX_OUTPUT_BYTES": str(limits.max_output_bytes),
                "PYTHONIOENCODING": "utf-8",
            }
            if os.name == "nt":
                env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
            proc = subprocess.Popen(  # noqa: S603 - fixed argv: the bundled runner
                [sys.executable, "-I", "-B", str(Path(sandbox_runner.__file__).resolve())],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=work,
                env=env,
            )
            out, err, run.timed_out, run.cancelled = _communicate(
                proc,
                bundle,
                deadline=started + limits.timeout_seconds + 30,
                cancelled=cancelled,
                kill=proc.kill,
            )
            run.exit_code = proc.returncode
            run.runner_error = _runner_error(err) if run.exit_code == 3 else None
            if run.exit_code == 0 and not (run.timed_out or run.cancelled):
                run.results = parse_results(out, sorted(inputs), limits.max_output_bytes)
        run.duration_ms = round((time.monotonic() - started) * 1000, 1)
        return run


_SANDBOXES: dict[tuple[str, str, str], Sandbox] = {}


def create_sandbox(settings: Settings) -> Sandbox | None:
    """The configured sandbox (cached per configuration), or None when execution is disabled."""
    mode = settings.execution_sandbox
    if mode == "disabled":
        return None
    key = (mode, settings.execution_runner_image, settings.execution_docker_bin)
    if key not in _SANDBOXES:
        _SANDBOXES[key] = DockerSandbox(settings) if mode == "docker" else ProcessSandbox()
    return _SANDBOXES[key]
