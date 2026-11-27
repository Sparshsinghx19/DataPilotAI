"""Local file storage for uploaded knowledge documents.

Uploads are streamed to a temporary file (hashing and size-checking as bytes arrive), verified
against the declared extension by content sniffing, then atomically moved to a server-generated
key ``documents/<uuid4 hex>/original.<ext>``. Client filenames are never used to build paths.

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
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO

from app.knowledge.types import SUPPORTED_EXTENSIONS, StorageError, StoredFile

logger = logging.getLogger(__name__)

DOCUMENTS_DIR = "documents"
TMP_DIR = "tmp"
MAX_DISPLAY_FILENAME_LENGTH = 255
DEFAULT_DISPLAY_FILENAME = "document"
_SNIFF_BYTES = 8 * 1024
_PDF_WHITESPACE_WINDOW = 1024

_EXTENSION_ALTERNATION = "|".join(sorted(re.escape(ext) for ext in SUPPORTED_EXTENSIONS))
_STORAGE_KEY_RE = re.compile(
    rf"^{DOCUMENTS_DIR}/[0-9a-f]{{32}}/original\.(?:{_EXTENSION_ALTERNATION})$"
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


def _remove_dir_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.rmdir()


class DocumentStorage:
    """Stores original documents under ``<base_dir>/documents``; temp files in ``tmp``."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = Path(base_dir)

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    @property
    def _documents_dir(self) -> Path:
        return self._base_dir / DOCUMENTS_DIR

    @property
    def _tmp_dir(self) -> Path:
        return self._base_dir / TMP_DIR

    async def save_stream(
        self, chunks: AsyncIterator[bytes], *, filename: str, max_bytes: int
    ) -> StoredFile:
        extension = extension_for(filename)
        content_type = SUPPORTED_EXTENSIONS[extension]

        try:
            await asyncio.to_thread(self._tmp_dir.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(self._documents_dir.mkdir, parents=True, exist_ok=True)
        except OSError:
            logger.exception("storage_dirs_unavailable")
            raise StorageError("storage_io_error", "The file could not be stored.") from None

        tmp_path = self._tmp_dir / f"{uuid.uuid4().hex}.part"
        final_dir: Path | None = None
        final_path: Path | None = None
        handle: BinaryIO | None = None
        moved = False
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
                    raise StorageError(
                        "file_too_large", "The file exceeds the maximum allowed size."
                    )
                if len(head) < _SNIFF_BYTES:
                    head.extend(chunk[: _SNIFF_BYTES - len(head)])
                digest.update(chunk)
                await asyncio.to_thread(handle.write, chunk)

            if total == 0:
                raise StorageError("empty_file", "The uploaded file is empty.")
            _verify_content(extension, bytes(head))

            await asyncio.to_thread(_flush_and_close, handle)
            handle = None

            doc_id = uuid.uuid4().hex
            storage_key = f"{DOCUMENTS_DIR}/{doc_id}/original.{extension}"
            final_dir = self._documents_dir / doc_id
            await asyncio.to_thread(final_dir.mkdir)
            final_path = final_dir / f"original.{extension}"
            await asyncio.to_thread(os.replace, tmp_path, final_path)
            moved = True
            return StoredFile(
                storage_key=storage_key,
                size_bytes=total,
                sha256=digest.hexdigest(),
                extension=extension,
                content_type=content_type,
            )
        except OSError:
            logger.exception("storage_write_failed")
            raise StorageError("storage_io_error", "The file could not be stored.") from None
        finally:
            # BaseException-safe cleanup (also runs on CancelledError). Uses synchronous calls:
            # awaiting inside a cancelled task's finally block is not reliable.
            if handle is not None:
                with contextlib.suppress(OSError):
                    handle.close()
            if not moved:
                _remove_file_quietly(tmp_path)
                if final_path is not None:
                    _remove_file_quietly(final_path)
                if final_dir is not None:
                    _remove_dir_quietly(final_dir)

    def resolve(self, storage_key: str) -> Path:
        """Map a server-generated key to an absolute path, rejecting anything else."""
        if not isinstance(storage_key, str) or not _STORAGE_KEY_RE.fullmatch(storage_key):
            raise StorageError("invalid_storage_key", "Invalid storage key.")
        base = self._base_dir.resolve()
        resolved = (base / storage_key).resolve()
        if not resolved.is_relative_to(base):
            raise StorageError("invalid_storage_key", "Invalid storage key.")
        return resolved

    async def delete(self, storage_key: str) -> None:
        """Remove a stored file and its (now empty) directory. Idempotent."""
        path = self.resolve(storage_key)
        try:
            await asyncio.to_thread(path.unlink, missing_ok=True)
        except OSError:
            logger.exception("storage_delete_failed")
            raise StorageError("storage_io_error", "The file could not be deleted.") from None
        parent = path.parent
        if parent.exists():
            with contextlib.suppress(OSError):
                # rmdir only succeeds when empty; never remove unrelated content.
                await asyncio.to_thread(parent.rmdir)

    def exists(self, storage_key: str) -> bool:
        return self.resolve(storage_key).is_file()


def _open_exclusive(path: Path) -> BinaryIO:
    return path.open("xb")


def _flush_and_close(handle: BinaryIO) -> None:
    try:
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
