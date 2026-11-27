"""Tests for app.knowledge.extraction. PDFs are generated in-test (no fixtures, no network)."""

from __future__ import annotations

import io
import itertools
import json
import time
from pathlib import Path

import pypdf
import pytest

import app.knowledge.extraction as extraction
from app.knowledge.extraction import extract_document
from app.knowledge.types import ExtractionError, ExtractionLimits

LIMITS = ExtractionLimits(max_pages=50, max_chars=100_000, timeout_seconds=30.0)


def _escape_pdf_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(pages: list[list[str]]) -> bytes:
    """Hand-built minimal PDF with a valid xref; each page shows its lines in Helvetica."""
    page_count = len(pages)
    font_id = 3
    first_page_id = 4
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        font_id: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    kids = []
    for i, lines in enumerate(pages):
        page_id = first_page_id + 2 * i
        content_id = page_id + 1
        kids.append(f"{page_id} 0 R")
        ops = ["BT", "/F1 12 Tf", "14 TL", "72 720 Td"]
        for line in lines:
            ops.append(f"({_escape_pdf_string(line)}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {page_count} >>".encode()

    out = bytearray(b"%PDF-1.4\n")
    max_id = max(objects)
    offsets: dict[int, int] = {}
    for obj_id in range(1, max_id + 1):
        offsets[obj_id] = len(out)
        out += f"{obj_id} 0 obj\n".encode() + objects[obj_id] + b"\nendobj\n"
    xref_offset = len(out)
    out += f"xref\n0 {max_id + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for obj_id in range(1, max_id + 1):
        out += f"{offsets[obj_id]:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {max_id + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(out)


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _code(exc: pytest.ExceptionInfo[ExtractionError]) -> str:
    return exc.value.code


# --------------------------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------------------------


def test_pdf_multi_page_numbers_preserved(tmp_path: Path) -> None:
    pdf = build_pdf([["Alpha page one"], [], ["Gamma   page   three", "second line"]])
    doc = extract_document(_write(tmp_path, "a.pdf", pdf), "pdf", LIMITS)

    assert doc.page_count == 3
    assert [b.page_number for b in doc.blocks] == [1, 3]
    assert "Alpha page one" in doc.blocks[0].text
    assert "Gamma page three" in doc.blocks[1].text  # whitespace runs collapsed
    assert all(b.section_path == () for b in doc.blocks)
    assert doc.char_count == sum(len(b.text) for b in doc.blocks)
    assert doc.metadata["parser"] == "pypdf"
    assert doc.metadata["parser_version"] == pypdf.__version__
    assert doc.metadata["pages_with_text"] == 2
    assert doc.metadata["empty_pages"] == [2]
    assert doc.metadata["failed_pages"] == []
    json.dumps(doc.metadata)  # JSON-safe


def test_pdf_extension_case_insensitive(tmp_path: Path) -> None:
    doc = extract_document(_write(tmp_path, "a.pdf", build_pdf([["Hi there"]])), "PDF", LIMITS)
    assert doc.blocks[0].text == "Hi there"


def test_pdf_encrypted(tmp_path: Path) -> None:
    writer = pypdf.PdfWriter(clone_from=io.BytesIO(build_pdf([["secret text"]])))
    writer.encrypt(user_password="", owner_password="owner")
    buffer = io.BytesIO()
    writer.write(buffer)
    path = _write(tmp_path, "enc.pdf", buffer.getvalue())
    with pytest.raises(ExtractionError) as exc:
        extract_document(path, "pdf", LIMITS)
    assert _code(exc) == "pdf_encrypted"


@pytest.mark.parametrize(
    "data",
    [b"\x89PNG\r\n\x1a\n not a pdf at all", b"%PDF-1.4\n garbage without objects", b""],
)
def test_pdf_malformed(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(ExtractionError) as exc:
        extract_document(_write(tmp_path, "bad.pdf", data), "pdf", LIMITS)
    assert _code(exc) in {"pdf_malformed", "document_empty"}
    if not data.startswith(b"%PDF"):
        assert _code(exc) == "pdf_malformed"
    assert "bad.pdf" not in exc.value.message


def test_pdf_page_limit(tmp_path: Path) -> None:
    path = _write(tmp_path, "many.pdf", build_pdf([["p"]] * 4))
    with pytest.raises(ExtractionError) as exc:
        extract_document(path, "pdf", ExtractionLimits(max_pages=3, max_chars=1000))
    assert _code(exc) == "pdf_too_many_pages"
    doc = extract_document(path, "pdf", ExtractionLimits(max_pages=4, max_chars=1000))
    assert doc.page_count == 4


def test_pdf_without_text_is_empty(tmp_path: Path) -> None:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(ExtractionError) as exc:
        extract_document(_write(tmp_path, "blank.pdf", buffer.getvalue()), "pdf", LIMITS)
    assert _code(exc) == "document_empty"


def test_pdf_max_chars(tmp_path: Path) -> None:
    path = _write(tmp_path, "big.pdf", build_pdf([["x" * 60], ["y" * 60]]))
    with pytest.raises(ExtractionError) as exc:
        extract_document(path, "pdf", ExtractionLimits(max_pages=10, max_chars=100))
    assert _code(exc) == "document_too_large"


def test_pdf_page_failure_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = pypdf.PageObject.extract_text
    calls = {"n": 0}

    def flaky(self: pypdf.PageObject, *args: object, **kwargs: object) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("boom")
        return original(self)

    monkeypatch.setattr(pypdf.PageObject, "extract_text", flaky)
    path = _write(tmp_path, "f.pdf", build_pdf([["one"], ["two"]]))
    doc = extract_document(path, "pdf", LIMITS)
    assert doc.metadata["failed_pages"] == [1]
    assert [b.page_number for b in doc.blocks] == [2]


def test_pdf_strips_control_chars() -> None:
    raw = "a\x00b\x07c  \t d\r\n\n\n\ne"
    assert extraction._normalise_pdf_text(raw) == "abc d\n\ne"


def test_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = itertools.count(0.0, 100.0)  # every clock read advances 100 seconds
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    path = _write(tmp_path, "t.pdf", build_pdf([["a"], ["b"]]))
    with pytest.raises(ExtractionError) as exc:
        extract_document(
            path, "pdf", ExtractionLimits(max_pages=5, max_chars=100, timeout_seconds=1)
        )
    assert _code(exc) == "extraction_timeout"


# --------------------------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------------------------

MARKDOWN = """Intro paragraph before headings.

# Data Standards

Top-level body.

## Validation

### Customer IDs ###

IDs must be 10 digits.

```python
# not a heading
x = 1
```

~~~
## also not a heading
~~~

## Naming

Use snake_case.

# Appendix
"""


def test_markdown_sections(tmp_path: Path) -> None:
    doc = extract_document(_write(tmp_path, "a.md", MARKDOWN.encode()), "md", LIMITS)
    paths = [b.section_path for b in doc.blocks]
    assert paths == [
        (),
        ("Data Standards",),
        ("Data Standards", "Validation", "Customer IDs"),
        ("Data Standards", "Naming"),
    ]
    assert doc.blocks[0].text == "Intro paragraph before headings."
    assert doc.blocks[1].text.startswith("Data Standards\n\nTop-level body.")
    customer = doc.blocks[2].text
    assert customer.startswith("Customer IDs\n\n")
    assert "#" not in customer.split("\n")[0]
    assert "# not a heading" in customer
    assert "## also not a heading" in customer
    assert all(b.page_number is None for b in doc.blocks)
    assert doc.page_count is None
    assert doc.metadata == {"parser": "markdown", "heading_count": 5, "section_count": 4}
    assert doc.char_count == sum(len(b.text) for b in doc.blocks)


def test_markdown_markdown_extension_and_sibling_levels(tmp_path: Path) -> None:
    text = "# A\na\n### Deep\nd\n## B\nb\n# C\nc\n#NoSpace is text\n"
    doc = extract_document(_write(tmp_path, "a.markdown", text.encode()), "markdown", LIMITS)
    assert [b.section_path for b in doc.blocks] == [
        ("A",),
        ("A", "Deep"),
        ("A", "B"),
        ("C",),
    ]
    assert "#NoSpace is text" in doc.blocks[-1].text


def test_markdown_headings_only_is_empty(tmp_path: Path) -> None:
    with pytest.raises(ExtractionError) as exc:
        extract_document(_write(tmp_path, "h.md", b"# One\n## Two\n\n"), "md", LIMITS)
    assert _code(exc) == "document_empty"


def test_markdown_crlf_and_nfc(tmp_path: Path) -> None:
    data = "# Café\r\nbody\r\n".encode()
    doc = extract_document(_write(tmp_path, "c.md", data), "md", LIMITS)
    assert doc.blocks[0].section_path == ("Café",)
    assert "\r" not in doc.blocks[0].text


def test_markdown_max_chars(tmp_path: Path) -> None:
    data = ("# A\n" + "a" * 80 + "\n# B\n" + "b" * 80 + "\n").encode()
    with pytest.raises(ExtractionError) as exc:
        extract_document(
            _write(tmp_path, "big.md", data), "md", ExtractionLimits(max_pages=1, max_chars=100)
        )
    assert _code(exc) == "document_too_large"


# --------------------------------------------------------------------------------------------
# Plain text
# --------------------------------------------------------------------------------------------


def test_txt_bom_and_single_block(tmp_path: Path) -> None:
    data = b"\xef\xbb\xbfFirst para.\r\n\r\n\r\n\r\nSecond\x07 para.\n"
    doc = extract_document(_write(tmp_path, "a.txt", data), "txt", LIMITS)
    assert len(doc.blocks) == 1
    block = doc.blocks[0]
    assert block.text == "First para.\n\nSecond para."
    assert block.page_number is None
    assert block.section_path == ()
    assert doc.page_count is None
    assert doc.char_count == len(block.text)
    assert doc.metadata == {"parser": "text", "line_count": 3}


def test_txt_keeps_tabs(tmp_path: Path) -> None:
    doc = extract_document(_write(tmp_path, "t.txt", b"a\tb"), "txt", LIMITS)
    assert doc.blocks[0].text == "a\tb"


@pytest.mark.parametrize("ext", ["txt", "md"])
def test_invalid_utf8(tmp_path: Path, ext: str) -> None:
    with pytest.raises(ExtractionError) as exc:
        extract_document(_write(tmp_path, f"x.{ext}", b"caf\xe9 latin-1"), ext, LIMITS)
    assert _code(exc) == "text_decode_error"


@pytest.mark.parametrize("ext", ["txt", "md"])
def test_nul_is_binary(tmp_path: Path, ext: str) -> None:
    with pytest.raises(ExtractionError) as exc:
        extract_document(_write(tmp_path, f"x.{ext}", b"text\x00more"), ext, LIMITS)
    assert _code(exc) == "binary_content"


def test_txt_empty(tmp_path: Path) -> None:
    with pytest.raises(ExtractionError) as exc:
        extract_document(_write(tmp_path, "e.txt", b"  \n\n \t\n"), "txt", LIMITS)
    assert _code(exc) == "document_empty"


def test_txt_max_chars(tmp_path: Path) -> None:
    path = _write(tmp_path, "big.txt", b"z" * 101)
    with pytest.raises(ExtractionError) as exc:
        extract_document(path, "txt", ExtractionLimits(max_pages=1, max_chars=100))
    assert _code(exc) == "document_too_large"
    doc = extract_document(path, "txt", ExtractionLimits(max_pages=1, max_chars=101))
    assert doc.char_count == 101


def test_unsupported_extension(tmp_path: Path) -> None:
    with pytest.raises(ExtractionError):
        extract_document(_write(tmp_path, "x.docx", b"PK"), "docx", LIMITS)
