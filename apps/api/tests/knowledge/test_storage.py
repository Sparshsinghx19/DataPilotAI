"""Tests for app.knowledge.storage (no network, no FastAPI)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from uuid import UUID

import pytest

from app.knowledge.storage import DocumentStorage, extension_for, sanitize_display_filename
from app.knowledge.types import StorageError, StoredFile

PDF_BYTES = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"

WS = UUID("44444444-4444-4444-8444-444444444444")


async def _aiter(chunks: Iterable[bytes]) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


def _save(
    storage: DocumentStorage, chunks: Iterable[bytes], filename: str, max_bytes: int = 1024
) -> StoredFile:
    return asyncio.run(
        storage.save_stream(_aiter(chunks), workspace_id=WS, filename=filename, max_bytes=max_bytes)
    )


def _tmp_files(base: Path) -> list[Path]:
    tmp = base / "tmp"
    return list(tmp.iterdir()) if tmp.exists() else []


def _document_dirs(base: Path) -> list[Path]:
    docs = base / "ws" / str(WS) / "documents"
    return list(docs.iterdir()) if docs.exists() else []


# --------------------------------------------------------------------------------------------
# sanitize_display_filename / extension_for
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\me\\Docs\\notes.md", "notes.md"),
        ("dir/sub\\mixed.txt", "mixed.txt"),
        ("  spaced   out\tname .txt ", "spaced out name .txt"),
        ("bad\x00\x07name\x1b.txt", "badname.txt"),
        ("cafe\u0301.md", "caf\u00e9.md"),
        (None, "document"),
        ("", "document"),
        ("   ", "document"),
        ("folder/", "document"),
        ("..", "document"),
        ("\x00\x01", "document"),
    ],
)
def test_sanitize_display_filename(raw: str | None, expected: str) -> None:
    assert sanitize_display_filename(raw) == expected


def test_sanitize_display_filename_truncates_keeping_extension() -> None:
    result = sanitize_display_filename("a" * 400 + ".pdf")
    assert len(result) == 255
    assert result.endswith(".pdf")


def test_sanitize_display_filename_truncates_without_extension() -> None:
    assert len(sanitize_display_filename("b" * 400)) == 255


@pytest.mark.parametrize(
    ("name", "ext"),
    [
        ("a.pdf", "pdf"),
        ("A.PDF", "pdf"),
        ("x.Md", "md"),
        ("y.markdown", "markdown"),
        ("z.txt", "txt"),
    ],
)
def test_extension_for_supported(name: str, ext: str) -> None:
    assert extension_for(name) == ext


@pytest.mark.parametrize("name", ["a.exe", "noext", "a.pdf.exe", "", "a.", ".bashrc", "a.docx"])
def test_extension_for_unsupported(name: str) -> None:
    with pytest.raises(StorageError) as exc:
        extension_for(name)
    assert exc.value.code == "unsupported_file_type"
    assert "PDF" in exc.value.message


# --------------------------------------------------------------------------------------------
# save_stream
# --------------------------------------------------------------------------------------------


def test_save_pdf_success_and_checksum(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    chunks = [PDF_BYTES[:10], b"", PDF_BYTES[10:]]
    stored = _save(storage, chunks, "Quarterly Report.PDF")

    assert stored.extension == "pdf"
    assert stored.content_type == "application/pdf"
    assert stored.size_bytes == len(PDF_BYTES)
    assert stored.sha256 == hashlib.sha256(PDF_BYTES).hexdigest()
    assert stored.storage_key.startswith(f"ws/{WS}/documents/")
    assert stored.storage_key.endswith("/original.pdf")
    assert "Quarterly" not in stored.storage_key
    path = storage.resolve(stored.storage_key)
    assert path.read_bytes() == PDF_BYTES
    assert asyncio.run(storage.exists(stored.storage_key))
    assert _tmp_files(tmp_path) == []


def test_save_pdf_allows_leading_whitespace(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    stored = _save(storage, [b"\r\n  \n" + PDF_BYTES], "a.pdf")
    assert stored.size_bytes == len(PDF_BYTES) + 5


def test_save_text_and_markdown(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    md = _save(storage, [b"# Title\n", b"body\n"], "notes.md")
    txt = _save(storage, ["h\u00e9llo".encode()], "x.txt")
    assert md.content_type == "text/markdown"
    assert txt.content_type == "text/plain"
    assert md.storage_key != txt.storage_key


def test_unique_keys_for_identical_uploads(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    a = _save(storage, [b"same"], "a.txt")
    b = _save(storage, [b"same"], "a.txt")
    assert a.storage_key != b.storage_key
    assert a.sha256 == b.sha256


def test_unsupported_extension_rejected_before_writing(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        _save(storage, [b"MZ"], "evil.exe")
    assert exc.value.code == "unsupported_file_type"
    assert _tmp_files(tmp_path) == []


def test_size_limit_enforced_mid_stream(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    consumed: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for i in range(100):
            consumed.append(i)
            yield b"x" * 100

    with pytest.raises(StorageError) as exc:
        asyncio.run(
            storage.save_stream(chunks(), workspace_id=WS, filename="big.txt", max_bytes=250)
        )
    assert exc.value.code == "file_too_large"
    assert len(consumed) == 3  # aborted as soon as the limit was exceeded
    assert _tmp_files(tmp_path) == []
    assert _document_dirs(tmp_path) == []


def test_exact_size_limit_allowed(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    stored = _save(storage, [b"x" * 100], "ok.txt", max_bytes=100)
    assert stored.size_bytes == 100


def test_empty_file_rejected(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        _save(storage, [b"", b""], "empty.txt")
    assert exc.value.code == "empty_file"
    assert _tmp_files(tmp_path) == []


def test_garbage_pdf_is_type_mismatch(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        _save(storage, [b"\x89PNG\r\n\x1a\n garbage bytes"], "fake.pdf")
    assert exc.value.code == "file_type_mismatch"
    assert _tmp_files(tmp_path) == []
    assert _document_dirs(tmp_path) == []


def test_pdf_magic_beyond_whitespace_window_rejected(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        _save(storage, [b" " * 1100 + PDF_BYTES], "late.pdf", max_bytes=4096)
    assert exc.value.code == "file_type_mismatch"


def test_binary_text_file_rejected(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        _save(storage, [b"hello", b"\x00world"], "bin.md")
    assert exc.value.code == "file_type_mismatch"
    assert _tmp_files(tmp_path) == []


def test_cancellation_cleans_temp_file(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)

    async def chunks() -> AsyncIterator[bytes]:
        yield b"partial data"
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            storage.save_stream(chunks(), workspace_id=WS, filename="c.txt", max_bytes=1024)
        )
    assert _tmp_files(tmp_path) == []
    assert _document_dirs(tmp_path) == []


def test_task_cancellation_cleans_temp_file(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    started = asyncio.Event()

    async def chunks() -> AsyncIterator[bytes]:
        yield b"first"
        started.set()
        await asyncio.sleep(10)
        yield b"never"

    async def run() -> None:
        task = asyncio.create_task(
            storage.save_stream(chunks(), workspace_id=WS, filename="c.txt", max_bytes=1024)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert _tmp_files(tmp_path) == []
    assert _document_dirs(tmp_path) == []


def test_other_exception_from_stream_cleans_up(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)

    async def chunks() -> AsyncIterator[bytes]:
        yield b"data"
        raise RuntimeError("client disconnected")

    with pytest.raises(RuntimeError):
        asyncio.run(
            storage.save_stream(chunks(), workspace_id=WS, filename="c.txt", max_bytes=1024)
        )
    assert _tmp_files(tmp_path) == []


# --------------------------------------------------------------------------------------------
# resolve / exists / delete
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "../x",
        "documents/../../etc",
        "ws/not-a-uuid/documents/" + "a" * 32 + "/original.pdf",
        f"ws/{WS}/../documents/" + "a" * 32 + "/original.pdf",
        f"ws/{WS}/" + "a" * 32 + "/original.pdf",
        "documents/../../etc/passwd",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "\\\\server\\share\\x.pdf",
        "documents\\" + "a" * 32 + "\\original.pdf",
        "documents/" + "a" * 32 + "/original.exe",
        "documents/" + "A" * 32 + "/original.pdf",
        "documents/" + "a" * 31 + "/original.pdf",
        "documents/" + "a" * 32 + "/other.pdf",
        "documents/" + "a" * 32 + "/original.pdf/../../x",
        "documents/" + "a" * 32 + "/original.pdf\n",
        "tmp/" + "a" * 32 + ".part",
        "",
    ],
)
def test_resolve_rejects_invalid_keys(tmp_path: Path, key: str) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        storage.resolve(key)
    assert exc.value.code == "invalid_storage_key"
    assert str(tmp_path) not in exc.value.message


def test_resolve_valid_key_inside_base(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    key = "documents/" + "0" * 32 + "/original.md"
    resolved = storage.resolve(key)
    assert resolved.is_relative_to(tmp_path.resolve())
    scoped = storage.resolve(f"ws/{WS}/documents/" + "0" * 32 + "/original.md")
    assert scoped.is_relative_to(tmp_path.resolve())
    assert not asyncio.run(storage.exists(key))


def test_delete_is_idempotent_and_removes_dir(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    stored = _save(storage, [b"content"], "d.txt")
    path = storage.resolve(stored.storage_key)
    asyncio.run(storage.delete(stored.storage_key))
    assert not path.exists()
    assert not path.parent.exists()
    assert not asyncio.run(storage.exists(stored.storage_key))
    asyncio.run(storage.delete(stored.storage_key))  # second delete is a no-op
    asyncio.run(storage.delete("documents/" + "f" * 32 + "/original.pdf"))


def test_delete_rejects_invalid_key(tmp_path: Path) -> None:
    storage = DocumentStorage(tmp_path)
    with pytest.raises(StorageError) as exc:
        asyncio.run(storage.delete("../outside.txt"))
    assert exc.value.code == "invalid_storage_key"
