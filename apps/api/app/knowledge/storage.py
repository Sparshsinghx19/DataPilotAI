"""Storage of uploaded knowledge documents.

Uploads are streamed to a temporary file (hashing and size-checking as bytes arrive), verified
against the declared extension by content sniffing, then stored through the configured
``ObjectStorage`` backend (local disk or S3) under a server-generated
key ``ws/<workspace uuid>/documents/<uuid4 hex>/original.<ext>`` (keys created before
multi-tenancy have no ``ws/<id>/`` prefix and remain valid). Client filenames are never used to
build paths.

Framework-agnostic: no FastAPI imports. Error messages are client-safe (no paths, no exception
text).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.db.object_storage import LocalObjectStorage, ObjectStorage
from app.knowledge.types import SUPPORTED_EXTENSIONS, StorageError, StoredFile

logger = logging.getLogger(__name__)

DOCUMENTS_DIR = "documents"
TMP_DIR = "tmp"
MAX_DISPLAY_FILENAME_LENGTH = 255
DEFAULT_DISPLAY_FILENAME = "document"
_SNIFF_BYTES = 8 * 1024
_PDF_WHITESPACE_WINDOW = 1024

_EXTENSION_ALTERNATION = "|".join(sorted(re.escape(ext) for ext in SUPPORTED_EXTENSIONS))
WORKSPACES_DIR = "ws"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_STORAGE_KEY_RE = re.compile(
    rf"^(?:{WORKSPACES_DIR}/{_UUID}/)?{DOCUMENTS_DIR}/[0-9a-f]{{32}}/original\."
    rf"(?:{_EXTENSION_ALTERNATION})$"
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_WHITESPACE_RE = re.compile(r"\s+")

_UNSUPPORTED_MESSAGE = "Only PDF, Markdown (.md) and text (.txt) files are supported."


def sanitize_display_filename(name: str | None) -> str:
    """Return a safe, human-readable filename for display only (never used for paths)."""
    if not name:
        return DEFAULT_DISPLAY_FILENAME
    base = re.split(r"[\\/]", name)[-1]
    base = unicodedata.normalize("NFC", base)
    base = _WHITESPACE_RE.sub(" ", base)
    base = _CONTROL_CHARS_RE.sub("", base).strip()
    if base in {"", ".", ".."}:
        return DEFAULT_DISPLAY_FILENAME
    if len(base) > MAX_DISPLAY_FILENAME_LENGTH:
        stem, dot, ext = base.rpartition(".")
        # Keep a short extension if there is one; otherwise hard-truncate.
        if dot and stem and 0 < len(ext) <= 16:
            keep = MAX_DISPLAY_FILENAME_LENGTH - len(ext) - 1
            base = stem[:keep].rstrip() + "." + ext
        else:
            base = base[:MAX_DISPLAY_FILENAME_LENGTH].rstrip()
    return base or DEFAULT_DISPLAY_FILENAME


def extension_for(filename: str) -> str:
    """Return the normalised (lowercase, no dot) extension, or raise if unsupported."""
    base = re.split(r"[\\/]", filename or "")[-1].strip()
    _, dot, ext = base.rpartition(".")
    ext = ext.lower().strip()
    if not dot or ext not in SUPPORTED_EXTENSIONS:
        raise StorageError("unsupported_file_type", _UNSUPPORTED_MESSAGE)
    return ext


def _verify_content(extension: str, head: bytes) -> None:
    """Content sniffing: never trust the client's MIME type or the extension alone."""
    if extension == "pdf":
        window = head[:_PDF_WHITESPACE_WINDOW]
        if not window.lstrip(b" \t\r\n\f").startswith(b"%PDF-"):
            raise StorageError(
                "file_type_mismatch", "The file content does not match its PDF extension."
            )
        return
    if b"\x00" in head[:_SNIFF_BYTES]:
        raise StorageError(
            "file_type_mismatch", "The file appears to be binary, not a text document."
        )


def _remove_file_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


class DocumentStorage:
    """Document uploads on top of an ``ObjectStorage`` backend (local disk or S3).

    Uploads are spooled to ``<temp_dir>/<uuid>.part`` while hashing, size-capping and sniffing,
    then handed to the backend under a server-generated key. Only keys matching the document
    key pattern are ever read or deleted through this class.
    """

    def __init__(self, objects: ObjectStorage | Path) -> None:
        self._objects: ObjectStorage = (
            LocalObjectStorage(objects) if isinstance(objects, Path) else objects
        )

    @property
    def objects(self) -> ObjectStorage:
        return self._objects

    @property
    def _tmp_dir(self) -> Path:
        return self._objects.temp_dir

    async def save_stream(
        self,
        chunks: AsyncIterator[bytes],
        *,
        filename: str,
        max_bytes: int,
        workspace_id: uuid.UUID,
    ) -> StoredFile:
        extension = extension_for(filename)
        content_type = SUPPORTED_EXTENSIONS[extension]
        doc_id = uuid.uuid4().hex
        storage_key = (
            f"{WORKSPACES_DIR}/{workspace_id}/{DOCUMENTS_DIR}/{doc_id}/original.{extension}"
        )
        spooled = await spool_upload(
            chunks,
            self._tmp_dir,
            max_bytes=max_bytes,
            sniff=lambda head: _verify_content(extension, head),
        )
        try:
            await self._objects.put_file(storage_key, spooled.path, content_type=content_type)
        finally:
            # put_file consumes the file; this only matters if it failed before doing so.
            _remove_file_quietly(spooled.path)
        return StoredFile(
            storage_key=storage_key,
            size_bytes=spooled.size_bytes,
            sha256=spooled.sha256,
            extension=extension,
            content_type=content_type,
        )

    @staticmethod
    def validate(storage_key: str) -> str:
        if not isinstance(storage_key, str) or not _STORAGE_KEY_RE.fullmatch(storage_key):
            raise StorageError("invalid_storage_key", "Invalid storage key.")
        return storage_key

    def resolve(self, storage_key: str) -> Path:
        """Local backend only: map a document key to its absolute path."""
        key = self.validate(storage_key)
        if not isinstance(self._objects, LocalObjectStorage):
            raise StorageError("storage_io_error", "Local paths are not available.")
        return self._objects.path_for(key)

    def open_local(self, storage_key: str) -> contextlib.AbstractAsyncContextManager[Path]:
        return self._objects.open_local(self.validate(storage_key))

    async def delete(self, storage_key: str) -> None:
        """Remove a stored file. Idempotent."""
        await self._objects.delete(self.validate(storage_key))

    async def exists(self, storage_key: str) -> bool:
        return await self._objects.exists(self.validate(storage_key))

    async def list_document_keys(self) -> list[str]:
        """All stored document keys (legacy and per workspace), for the orphan sweep."""
        keys = await self._objects.list_keys(f"{DOCUMENTS_DIR}/")
        keys += await self._objects.list_keys(f"{WORKSPACES_DIR}/")
        return [key for key in keys if _STORAGE_KEY_RE.fullmatch(key)]


@dataclass(frozen=True)
class SpooledUpload:
    path: Path
    size_bytes: int
    sha256: str


async def spool_upload(
    chunks: AsyncIterator[bytes],
    tmp_dir: Path,
    *,
    max_bytes: int,
    sniff: Callable[[bytes], None] | None = None,
) -> SpooledUpload:
    """Stream an upload to a private temp file, hashing and enforcing ``max_bytes`` as bytes
    arrive (aborts at the first byte over the limit). Removes the file on any failure,
    including cancellation. ``sniff`` receives the first 8 KiB once the stream ends."""
    try:
        await asyncio.to_thread(tmp_dir.mkdir, parents=True, exist_ok=True)
    except OSError:
        logger.exception("storage_dirs_unavailable")
        raise StorageError("storage_io_error", "The file could not be stored.") from None
    tmp_path = tmp_dir / f"{uuid.uuid4().hex}.part"
    handle: BinaryIO | None = None
    done = False
    try:
        handle = await asyncio.to_thread(_open_exclusive, tmp_path)
        digest = hashlib.sha256()
        total = 0
        head = bytearray()
        async for chunk in chunks:
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise StorageError("file_too_large", "The file exceeds the maximum allowed size.")
            if len(head) < _SNIFF_BYTES:
                head.extend(chunk[: _SNIFF_BYTES - len(head)])
            digest.update(chunk)
            await asyncio.to_thread(handle.write, chunk)
        if total == 0:
            raise StorageError("empty_file", "The uploaded file is empty.")
        if sniff is not None:
            sniff(bytes(head))
        await asyncio.to_thread(_flush_and_close, handle)
        handle = None
        done = True
        return SpooledUpload(path=tmp_path, size_bytes=total, sha256=digest.hexdigest())
    except OSError:
        logger.exception("storage_write_failed")
        raise StorageError("storage_io_error", "The file could not be stored.") from None
    finally:
        # BaseException-safe cleanup (also on CancelledError). Synchronous on purpose:
        # awaiting inside a cancelled task's finally block is not reliable.
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()
        if not done:
            _remove_file_quietly(tmp_path)


def _open_exclusive(path: Path) -> BinaryIO:
    return path.open("xb")


def _flush_and_close(handle: BinaryIO) -> None:
    try:
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
