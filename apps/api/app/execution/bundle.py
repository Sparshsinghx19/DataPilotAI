"""Verification of a stored artifact package before it may run (docs/execution.md §Provenance).

Only compiler-generated packages reach a sandbox, and only after:

1. the stored package bytes match the recorded ``package_sha256`` (and the approval's);
2. the zip is well-formed and bounded: entry count, per-entry and total uncompressed size and
   compression ratio (archive bombs), a single top-level directory, no absolute or ``..`` paths,
   no symlinks or special files, no duplicates and exactly the files the compiler emits;
3. every file matches the hash in ``manifest.json`` and in the artifact row's ``files`` list,
   the manifest names the approved spec hash, target and compiler version, and the package was
   not compiled for a review-required version;
4. re-compiling the approved spec with the current compiler yields byte-identical code files
   (the compiler is deterministic), so the artifact provably implements the approved spec.

Nothing in the package is executed or imported here.
"""

from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from dataclasses import dataclass
from typing import Any

from app.compiler.core import compile_spec
from app.compiler.render import Provenance
from app.pipelines.spec import PipelineSpec

MAX_ENTRIES = 16
MAX_ENTRY_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_RATIO = 200
_EXPECTED = {
    "pandas": {
        "pipeline.py",
        "datapilot_runtime.py",
        "spec.json",
        "manifest.json",
        "README.md",
        "requirements.txt",
    },
}


_REQUIRED = {"pipeline.py", "datapilot_runtime.py", "spec.json", "manifest.json"}


class BundleError(ValueError):
    """The package failed verification. Deterministic: never retried."""


@dataclass(frozen=True)
class Expected:
    package_sha256: str
    spec_hash: str
    target: str
    compiler_version: str
    files: list[dict[str, Any]]  # the artifact row's recorded file hashes


def verify_package(data: bytes, expected: Expected) -> dict[str, str]:
    """Return the verified code files (``pipeline.py``, ``datapilot_runtime.py``)."""
    if hashlib.sha256(data).hexdigest() != expected.package_sha256:
        raise BundleError("the stored package does not match its recorded hash")
    allowed = _EXPECTED.get(expected.target)
    if allowed is None:
        raise BundleError(f"managed execution does not support the {expected.target} target")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise BundleError("the package is not a valid archive") from exc
    contents: dict[str, str] = {}
    with archive:
        infos = archive.infolist()
        if not 1 <= len(infos) <= MAX_ENTRIES:
            raise BundleError("the package has an unexpected number of entries")
        roots = {info.filename.split("/", 1)[0] for info in infos}
        if len(roots) != 1:
            raise BundleError("the package must have a single top-level directory")
        root = roots.pop()
        total = 0
        for info in infos:
            name = info.filename
            mode = (info.external_attr >> 16) & 0xFFFF
            if (
                name.startswith(("/", "\\"))
                or "\\" in name
                or ".." in name.split("/")
                or ":" in name
                or info.is_dir()
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG)  # symlinks, devices
                or info.flag_bits & 0x1  # encrypted
            ):
                raise BundleError("the package contains an unsafe entry")
            relative = name[len(root) + 1 :] if name.startswith(root + "/") else ""
            if relative not in allowed or relative in contents:
                raise BundleError("the package contains an unexpected file")
            if info.file_size > MAX_ENTRY_BYTES or (
                info.compress_size and info.file_size / info.compress_size > MAX_RATIO
            ):
                raise BundleError("a package entry exceeds the size limits")
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise BundleError("the package exceeds the size limits")
            with archive.open(info) as handle:
                raw = handle.read(MAX_ENTRY_BYTES + 1)
            if len(raw) != info.file_size:
                raise BundleError("a package entry does not match its declared size")
            try:
                contents[relative] = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise BundleError("a package entry is not UTF-8 text") from exc
    if not set(contents) >= _REQUIRED:
        raise BundleError("the package is missing required files")
    try:
        manifest = json.loads(contents["manifest.json"])
    except ValueError as exc:
        raise BundleError("the package manifest is unreadable") from exc
    if (
        manifest.get("spec_sha256") != expected.spec_hash
        or manifest.get("target") != expected.target
        or manifest.get("compiler_version") != expected.compiler_version
        or (manifest.get("review") or {}).get("requires_review") is not False
    ):
        raise BundleError("the package manifest does not match the approved configuration")
    recorded = {f.get("path"): f.get("sha256") for f in expected.files}
    listed = {f.get("path"): f.get("sha256") for f in manifest.get("files", [])}
    for path in ("pipeline.py", "datapilot_runtime.py"):
        digest = hashlib.sha256(contents[path].encode("utf-8")).hexdigest()
        if digest != listed.get(path) or digest != recorded.get(path):
            raise BundleError(f"{path} does not match its recorded hash")
    return {p: contents[p] for p in ("pipeline.py", "datapilot_runtime.py")}


def verify_against_spec(
    files: dict[str, str], spec: PipelineSpec, target: str, provenance: Provenance
) -> None:
    """Deterministic recompilation must reproduce the packaged code byte for byte."""
    fresh = compile_spec(spec, target, provenance).files  # type: ignore[arg-type]
    for path, text in files.items():
        if fresh.get(path) != text:
            raise BundleError(f"{path} does not reproduce from the approved specification")
