"""Text extraction for knowledge documents (PDF, Markdown, plain text).

Synchronous and CPU/IO-bound: async callers must wrap ``extract_document`` in
``asyncio.to_thread``. Document content is untrusted data; nothing here interprets it beyond
splitting text. Errors carry stable, client-safe codes and never include content or paths.
No OCR: scanned PDFs without a text layer are reported as ``document_empty``.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

import pypdf

from app.knowledge.types import ExtractedDocument, ExtractionError, ExtractionLimits, TextBlock

logger = logging.getLogger(__name__)

_MAX_REPORTED_PAGES = 50

# Control characters except \t (\x09) and \n (\x0a); includes C1 controls.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_INLINE_WS_RE = re.compile(r"[^\S\n]+")  # any whitespace except newline
_MANY_NEWLINES_RE = re.compile(r"\n{3,}")
_ATX_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_ATX_CLOSING_RE = re.compile(r"(?:^|[ \t]+)#+[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


class _Deadline:
    def __init__(self, timeout_seconds: float) -> None:
        self._deadline = time.monotonic() + timeout_seconds

    def check(self) -> None:
        if time.monotonic() > self._deadline:
            raise ExtractionError(
                "extraction_timeout", "Text extraction took too long and was stopped."
            )


def extract_document(path: Path, extension: str, limits: ExtractionLimits) -> ExtractedDocument:
    """Extract text blocks with citation coordinates from a stored document."""
    deadline = _Deadline(limits.timeout_seconds)
    ext = extension.lower().lstrip(".")
    if ext == "pdf":
        return _extract_pdf(path, limits, deadline)
    if ext in {"md", "markdown"}:
        return _extract_markdown(path, limits, deadline)
    if ext == "txt":
        return _extract_text(path, limits, deadline)
    raise ExtractionError("unsupported_file_type", "This file type cannot be extracted.")


# --------------------------------------------------------------------------------------------
# Normalisation helpers
# --------------------------------------------------------------------------------------------


def _normalise_pdf_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_RE.sub("", text)
    lines = [_INLINE_WS_RE.sub(" ", line).strip() for line in text.split("\n")]
    joined = "\n".join(lines)
    return _MANY_NEWLINES_RE.sub("\n\n", joined).strip()


def _check_total(total: int, limits: ExtractionLimits) -> None:
    if total > limits.max_chars:
        raise ExtractionError(
            "document_too_large", "The document contains more text than the allowed maximum."
        )


def _empty_error() -> ExtractionError:
    return ExtractionError("document_empty", "No extractable text was found in the document.")


# --------------------------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------------------------


def _malformed() -> ExtractionError:
    return ExtractionError("pdf_malformed", "The PDF file could not be read.")


def _extract_pdf(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractedDocument:
    try:
        reader = pypdf.PdfReader(path, strict=False)
        encrypted = bool(reader.is_encrypted)
    except Exception:  # pypdf raises many types on malformed input
        logger.info("pdf_open_failed", exc_info=True)
        raise _malformed() from None
    if encrypted:
        raise ExtractionError("pdf_encrypted", "Password-protected PDFs are not supported.")

    try:
        page_count = len(reader.pages)
    except Exception:
        logger.info("pdf_page_tree_failed", exc_info=True)
        raise _malformed() from None
    if page_count > limits.max_pages:
        raise ExtractionError(
            "pdf_too_many_pages", "The PDF has more pages than the allowed maximum."
        )

    blocks: list[TextBlock] = []
    empty_pages: list[int] = []
    failed_pages: list[int] = []
    total = 0
    for index in range(page_count):
        deadline.check()
        page_number = index + 1
        try:
            raw = reader.pages[index].extract_text() or ""
        except Exception:
            logger.info("pdf_page_extract_failed", extra={"page": page_number}, exc_info=True)
            failed_pages.append(page_number)
            continue
        text = _normalise_pdf_text(raw)
        if not text:
            empty_pages.append(page_number)
            continue
        total += len(text)
        _check_total(total, limits)
        blocks.append(TextBlock(text=text, page_number=page_number))

    if not blocks:
        raise _empty_error()

    metadata: dict[str, Any] = {
        "parser": "pypdf",
        "parser_version": str(pypdf.__version__),
        "pages_with_text": len(blocks),
        "empty_pages": empty_pages[:_MAX_REPORTED_PAGES],
        "failed_pages": failed_pages[:_MAX_REPORTED_PAGES],
    }
    return ExtractedDocument(
        blocks=blocks, page_count=page_count, char_count=total, metadata=metadata
    )


# --------------------------------------------------------------------------------------------
# Text decoding (Markdown and TXT)
# --------------------------------------------------------------------------------------------


def _read_text(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        logger.info("text_read_failed", exc_info=True)
        raise ExtractionError("extraction_failed", "The document could not be read.") from None
    if b"\x00" in data:
        raise ExtractionError("binary_content", "The file contains binary content.")
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise ExtractionError("text_decode_error", "The file is not valid UTF-8 text.") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    return _CONTROL_RE.sub("", text)


def _tidy_lines(text: str) -> str:
    stripped = "\n".join(line.rstrip() for line in text.split("\n"))
    return _MANY_NEWLINES_RE.sub("\n\n", stripped).strip()


# --------------------------------------------------------------------------------------------
# Plain text
# --------------------------------------------------------------------------------------------


def _extract_text(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractedDocument:
    text = _tidy_lines(_read_text(path))
    deadline.check()
    if not text:
        raise _empty_error()
    _check_total(len(text), limits)
    return ExtractedDocument(
        blocks=[TextBlock(text=text)],
        page_count=None,
        char_count=len(text),
        metadata={"parser": "text", "line_count": text.count("\n") + 1},
    )


# --------------------------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------------------------


def _heading(line: str) -> tuple[int, str] | None:
    match = _ATX_HEADING_RE.match(line)
    if match is None:
        return None
    content = _ATX_CLOSING_RE.sub("", match.group(2) or "").strip()
    if not content:
        return None
    return len(match.group(1)), content


def _extract_markdown(
    path: Path, limits: ExtractionLimits, deadline: _Deadline
) -> ExtractedDocument:
    text = _read_text(path)
    deadline.check()

    # Each section: (section_path, heading title or None for preamble, body lines)
    sections: list[tuple[tuple[str, ...], str | None, list[str]]] = [((), None, [])]
    trail: list[tuple[int, str]] = []
    heading_count = 0
    fence: str | None = None

    for line in text.split("\n"):
        fence_match = _FENCE_RE.match(line)
        if fence is not None:
            if (
                fence_match is not None
                and fence_match.group(1)[0] == fence[0]
                and len(fence_match.group(1)) >= len(fence)
                and not fence_match.group(2).strip()
            ):
                fence = None
            sections[-1][2].append(line)
            continue
        if fence_match is not None and not (
            fence_match.group(1)[0] == "`" and "`" in fence_match.group(2)
        ):
            fence = fence_match.group(1)
            sections[-1][2].append(line)
            continue
        heading = _heading(line)
        if heading is None:
            sections[-1][2].append(line)
            continue
        level, title = heading
        heading_count += 1
        while trail and trail[-1][0] >= level:
            trail.pop()
        trail.append((level, title))
        sections.append((tuple(t for _, t in trail), title, []))

    blocks: list[TextBlock] = []
    total = 0
    for section_path, section_title, body_lines in sections:
        deadline.check()
        body = _tidy_lines("\n".join(body_lines))
        if not body:
            continue  # heading-only sections and empty preamble carry no content
        block_text = f"{section_title}\n\n{body}" if section_title is not None else body
        total += len(block_text)
        _check_total(total, limits)
        blocks.append(TextBlock(text=block_text, section_path=section_path))

    if not blocks:
        raise _empty_error()

    return ExtractedDocument(
        blocks=blocks,
        page_count=None,
        char_count=total,
        metadata={
            "parser": "markdown",
            "heading_count": heading_count,
            "section_count": len(blocks),
        },
    )
