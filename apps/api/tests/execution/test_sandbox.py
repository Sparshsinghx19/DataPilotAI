"""Sandbox protocol, artifact verification and failure policies executed through the sandbox.

The process sandbox runs everywhere (unit). The same cases run in the hardened Docker runner
under the ``integration`` marker (DATAPILOT_INTEGRATION=1, runner image built), together with
controlled, harmless security probes of the container boundary.
"""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import time
import zipfile
from typing import Any

import pytest

from app.compiler.core import compile_spec
from app.core.config import get_settings
from app.execution import bundle
from app.execution.sandbox import (
    CODE_FILES,
    DockerSandbox,
    Limits,
    ProcessSandbox,
    Sandbox,
    build_bundle,
    parse_results,
)
from tests.compiler.fixtures import all_ops_spec, provenance
from tests.compiler.test_failure_policies import POLICY_CASES, PolicyCase

LIMITS = Limits(60, 512, 1.0, 64, 64, 8 * 1024 * 1024, 8 * 1024 * 1024)


def code(spec: Any) -> dict[str, str]:
    files = compile_spec(spec, "pandas", provenance()).package_files
    return {n: files[n] for n in CODE_FILES}


def check_case(box: Sandbox, case: PolicyCase) -> None:
    run = box.run(
        code(case.spec),
        {"main": case.csv.encode()},
        limits=LIMITS,
        label="t-case",
        kind="synthetic",
    )
    assert run.exit_code == 0, run.runner_error
    res = run.results["main"]
    if case.failure:
        assert res.exit_code == 2
        assert (res.failure or {}).get("step") == case.failure
        assert res.output is None  # nothing published for a failed run
        return
    assert res.exit_code == 0, res.stderr_tail
    summary = res.summary or {}
    assert summary["status"] == case.status
    assert [w["code"] for w in summary["warnings"]] == case.warnings
    for key, value in case.counts.items():
        assert summary[key] == value, (key, summary)


@pytest.mark.parametrize("case", POLICY_CASES, ids=[c.name for c in POLICY_CASES])
def test_failure_policies_through_the_process_sandbox(case: PolicyCase) -> None:
    check_case(ProcessSandbox(), case)


def _tar(members: list[tuple[str, bytes, bytes]]) -> bytes:
    """(name, data, type) members; type b"0" file, b"2" symlink."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:") as archive:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == b"2":
                info.type = tarfile.SYMTYPE
                info.linkname = data.decode()
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _raw_runner(stdin: bytes, tmp_path: Any) -> subprocess.CompletedProcess[bytes]:
    import os
    import sys

    from app.execution import sandbox_runner

    env = {"DATAPILOT_WORK": str(tmp_path), "PYTHONIOENCODING": "utf-8"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", sandbox_runner.__file__],
        input=stdin,
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "members",
    [
        [("pipeline.py", b"", b"0"), ("datapilot_runtime.py", b"", b"0"), ("evil.py", b"", b"0")],
        [
            ("pipeline.py", b"", b"0"),
            ("datapilot_runtime.py", b"", b"0"),
            ("../escape.csv", b"", b"0"),
        ],
        [
            ("pipeline.py", b"", b"0"),
            ("datapilot_runtime.py", b"/etc/passwd", b"2"),
            ("inputs/main.csv", b"a\n", b"0"),
        ],
        [("pipeline.py", b"", b"0"), ("inputs/main.csv", b"a\n", b"0")],
        [
            ("pipeline.py", b"", b"0"),
            ("datapilot_runtime.py", b"", b"0"),
            ("inputs/Main.csv", b"a\n", b"0"),
        ],
    ],
    ids=["extra_file", "traversal", "symlink", "missing_runtime", "bad_input_name"],
)
def test_runner_refuses_unexpected_bundle_contents(members: Any, tmp_path: Any) -> None:
    proc = _raw_runner(_tar(members), tmp_path)
    assert proc.returncode == 3
    assert json.loads(proc.stderr.decode().splitlines()[-1])["runner_error"]
    assert not (tmp_path.parent / "escape.csv").exists()


def test_bundle_builder_and_result_parser_are_strict() -> None:
    with pytest.raises(ValueError, match="exactly"):
        build_bundle({"pipeline.py": "", "x.py": ""}, {"main": b""}, 10_000)
    with pytest.raises(ValueError, match="input names"):
        build_bundle({n: "" for n in CODE_FILES}, {"../x": b""}, 10_000)
    with pytest.raises(ValueError, match="input limit"):
        build_bundle({n: "" for n in CODE_FILES}, {"main": b"x" * 20_000}, 10_000)
    bad = _tar([("outputs/main/../../etc.csv", b"x", b"0")])
    with pytest.raises(ValueError, match="unexpected"):
        parse_results(bad, ["main"], 1000)
    link = _tar([("outputs/main/output.csv", b"/etc/passwd", b"2")])
    with pytest.raises(ValueError, match="unexpected"):
        parse_results(link, ["main"], 1000)
    big = _tar([("outputs/main/output.csv", b"x" * 3_000_000, b"0")])
    with pytest.raises(ValueError, match="limit"):
        parse_results(big, ["main"], 1000)


# ------------------------------------------------------------------- artifact verification


def _package(**changes: Any) -> tuple[bytes, bundle.Expected]:
    spec = all_ops_spec()
    out = compile_spec(spec, "pandas", provenance())
    expected = bundle.Expected(
        package_sha256="",
        spec_hash=provenance().spec_hash,
        target="pandas",
        compiler_version=out.manifest["compiler_version"],
        files=out.manifest["files"],
    )
    data = out.package
    if changes:
        files = {n: t for n, t in out.package_files.items()}
        root = f"{spec.metadata.name}-v{provenance().version}-pandas"
        entries = {f"{root}/{n}": t.encode() for n, t in files.items()}
        entries.update(changes.get("entries", {}))
        for name in changes.get("drop", []):
            entries.pop(f"{root}/{name}")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, blob in entries.items():
                info = zipfile.ZipInfo(name)
                if changes.get("symlink") == name:
                    info.external_attr = 0o120777 << 16
                archive.writestr(info, blob)
        data = buffer.getvalue()
    import hashlib

    expected = bundle.Expected(
        **{**expected.__dict__, "package_sha256": hashlib.sha256(data).hexdigest()}
    )
    return data, expected


def test_genuine_package_verifies_and_reproduces() -> None:
    data, expected = _package()
    files = bundle.verify_package(data, expected)
    assert set(files) == set(CODE_FILES)
    bundle.verify_against_spec(files, all_ops_spec(), "pandas", provenance())


def test_package_tampering_is_detected() -> None:
    data, expected = _package()
    with pytest.raises(bundle.BundleError, match="recorded hash"):
        bundle.verify_package(data + b"x", expected)
    with pytest.raises(bundle.BundleError, match="manifest"):
        bundle.verify_package(data, bundle.Expected(**{**expected.__dict__, "spec_hash": "e" * 64}))
    with pytest.raises(bundle.BundleError):
        bundle.verify_package(data, bundle.Expected(**{**expected.__dict__, "target": "sql"}))
    files = bundle.verify_package(data, expected)
    files["pipeline.py"] += "\nimport os\n"
    with pytest.raises(bundle.BundleError, match="reproduce"):
        bundle.verify_against_spec(files, all_ops_spec(), "pandas", provenance())


@pytest.mark.parametrize(
    "changes",
    [
        {"entries": {"../evil.py": b"x"}},
        {"entries": {"other-root/pipeline.py": b"x"}},
        {"entries": {"r/x.py": b"x"}},
        {"drop": ["datapilot_runtime.py"]},
    ],
    ids=["traversal", "second_root", "unexpected_file", "missing_file"],
)
def test_malicious_package_structure_is_rejected(changes: dict[str, Any]) -> None:
    data, expected = _package(**changes)
    with pytest.raises(bundle.BundleError):
        bundle.verify_package(data, expected)


def test_symlink_and_bomb_entries_are_rejected() -> None:
    spec = all_ops_spec()
    root = f"{spec.metadata.name}-v{provenance().version}-pandas"
    data, expected = _package(entries={f"{root}/README.md": b"x"}, symlink=f"{root}/README.md")
    with pytest.raises(bundle.BundleError, match="unsafe"):
        bundle.verify_package(data, expected)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{root}/README.md", b"0" * (5 * 1024 * 1024))
    import hashlib

    blob = buffer.getvalue()
    exp = bundle.Expected(
        **{**expected.__dict__, "package_sha256": hashlib.sha256(blob).hexdigest()}
    )
    with pytest.raises(bundle.BundleError, match="size"):
        bundle.verify_package(blob, exp)


# ------------------------------------------------------------------------- Docker (integration)


def _docker() -> DockerSandbox:
    box = DockerSandbox(get_settings())
    reason = box.check()
    if reason:
        pytest.skip(reason)
    return box


PROBE = """
import json, os, socket, subprocess, sys
r = {}
try:
    socket.create_connection(("1.1.1.1", 53), timeout=2); r["net"] = "open"
except OSError:
    r["net"] = "blocked"
try:
    socket.getaddrinfo("example.com", 80); r["dns"] = "resolves"
except OSError:
    r["dns"] = "blocked"
r["uid"] = os.getuid()
r["docker_sock"] = os.path.exists("/var/run/docker.sock")
SENSITIVE = ("PASSWORD", "SECRET", "TOKEN", "KEY", "POSTGRES", "REDIS")
r["secrets"] = sorted(k for k in os.environ if any(s in k for s in SENSITIVE))
for target in ("/etc/probe", "/opt/datapilot/probe", "/usr/probe"):
    try:
        open(target, "w"); r.setdefault("writable", []).append(target)
    except OSError:
        pass
r["caps"] = open("/proc/self/status").read().split("CapEff:")[1].split()[0]
r["nnp"] = open("/proc/self/status").read().split("NoNewPrivs:")[1].split()[0]
r["host_files"] = os.path.exists("/host") or os.path.exists("/var/lib/docker")
out = sys.argv[sys.argv.index("--output") + 1]
open(out, "w").write("a\\n1\\n")
print(json.dumps({"status": "succeeded", **r}))
"""


@pytest.mark.integration
def test_docker_runner_enforces_the_isolation_boundary() -> None:
    box = _docker()
    run = box.run(
        {"pipeline.py": PROBE, "datapilot_runtime.py": ""},
        {"main": b"a\n1\n"},
        limits=LIMITS,
        label="t-probe",
        kind="synthetic",
    )
    probe = run.results["main"].summary or {}
    assert probe["net"] == "blocked"
    assert probe["dns"] == "blocked"
    assert probe["uid"] == 10001
    assert probe["docker_sock"] is False
    assert probe["host_files"] is False
    assert probe["secrets"] == []
    assert "writable" not in probe  # read-only root filesystem
    assert int(probe["caps"], 16) == 0  # no capabilities
    assert probe["nnp"] == "1"  # no-new-privileges
    assert box.list_sandboxes() == [] or all(b["job"] != "t-probe" for b in box.list_sandboxes())


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "check"),
    [
        ("x = bytearray(900 * 1024 * 1024)\n", "oom"),
        ("import time\ntime.sleep(120)\n", "timeout"),
        (
            "import subprocess\nps = []\n"
            "for _ in range(200):\n"
            "    try:\n"
            "        ps.append(subprocess.Popen(['sleep', '5']))\n"
            "    except OSError:\n"
            '        print(\'{"status": "succeeded", "limited": true}\'); raise SystemExit(0)\n'
            'print(\'{"status": "succeeded", "limited": false}\')\n',
            "pids",
        ),
        (
            "import sys\nout = sys.argv[sys.argv.index('--output') + 1]\n"
            "open(out, 'w').write('x' * (9 * 1024 * 1024))\n"
            'print(\'{"status": "succeeded"}\')\n',
            "output",
        ),
    ],
    ids=["memory", "timeout", "processes", "output_size"],
)
def test_docker_resource_limits_are_enforced(source: str, check: str) -> None:
    box = _docker()
    limits = Limits(5 if check == "timeout" else 60, 256, 1.0, 64, 64, 8 << 20, 8 << 20)
    started = time.monotonic()
    run = box.run(
        {"pipeline.py": source, "datapilot_runtime.py": ""},
        {"main": b"a\n1\n"},
        limits=limits,
        label=f"t-{check}",
        kind="synthetic",
    )
    res = run.results.get("main")
    if check == "oom":
        assert run.oom_killed or (res is not None and res.exit_code not in (0, None))
    elif check == "timeout":
        assert (res is not None and res.timed_out) or run.timed_out
        assert time.monotonic() - started < 60
    elif check == "pids":
        assert res is not None
        assert (res.summary or {}).get("limited") is True
    else:
        assert res is not None
        assert res.output_too_large
        assert res.output is None
    names = [b["name"] for b in box.list_sandboxes()]
    assert f"dp-synt-t-{check}" not in names  # removed afterwards


@pytest.mark.integration
def test_docker_cancellation_stops_the_container_quickly() -> None:
    box = _docker()
    deadline = time.monotonic() + 3
    started = time.monotonic()
    run = box.run(
        {"pipeline.py": "import time\ntime.sleep(300)\n", "datapilot_runtime.py": ""},
        {"main": b"a\n1\n"},
        limits=Limits(300, 256, 1.0, 64, 64, 8 << 20, 8 << 20),
        label="t-cancel",
        kind="execution",
        cancelled=lambda: time.monotonic() > deadline,
    )
    assert run.cancelled
    assert time.monotonic() - started < 30
    assert all(b["job"] != "t-cancel" for b in box.list_sandboxes())


@pytest.mark.integration
@pytest.mark.parametrize("case", POLICY_CASES, ids=[c.name for c in POLICY_CASES])
def test_failure_policies_through_the_docker_runner(case: PolicyCase) -> None:
    check_case(_docker(), case)
