"""A document without any text is not added, one with little text is added (#554)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest

from openkb.cli import add_single_file
from openkb.converter import convert_document


def _scan(path: Path, *, text: str = "", picture: bool = True) -> Path:
    """Write a two-page PDF of full-page pictures, with *text* on the last page."""
    path.parent.mkdir(exist_ok=True)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100))
    pixmap.clear_with(200)
    with pymupdf.open() as doc:
        for _ in range(2):
            page = doc.new_page()
            if picture:
                page.insert_image(page.rect, pixmap=pixmap)
        if text:
            page.insert_text((72, 72), text)
        doc.save(path)
    return path


@pytest.mark.parametrize("picture", [True, False], ids=["pictures", "blank pages"])
def test_pdf_without_text_is_refused(kb_dir, picture):
    src = _scan(kb_dir / "input" / "scan.pdf", picture=picture)

    with pytest.raises(ValueError, match=r"scan\.pdf has no text\. It is probably a scan"):
        convert_document(src, kb_dir)

    assert not (kb_dir / "wiki" / "sources" / "scan.md").exists()


def test_add_says_why_and_leaves_nothing_behind(kb_dir, capsys):
    src = _scan(kb_dir / "input" / "scan.pdf")
    before = {p for p in kb_dir.rglob("*") if p.is_file()}

    with patch("openkb.agent.compiler.compile_short_doc") as compile_short_doc:
        status = add_single_file(src, kb_dir)

    assert status == "skipped"
    compile_short_doc.assert_not_called()
    out = capsys.readouterr().out
    assert "scan.pdf has no text" in out
    assert "text recognition (OCR)" in out
    after = {p for p in kb_dir.rglob("*") if p.is_file()}
    assert {p.name for p in after - before} <= {"ingest.lock"}


@pytest.mark.parametrize(
    ("name", "content"),
    [("empty.txt", ""), ("blank.md", " \n\n"), ("photo.md", "![](https://noname099.xyz/a.png)\n")],
)
def test_other_document_without_text_is_refused(kb_dir, name, content):
    src = kb_dir / "raw" / name
    src.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="has no text, so there is nothing to add") as error:
        convert_document(src, kb_dir)

    assert "scan" not in str(error.value)


def test_scan_with_little_text_is_added(kb_dir):
    src = _scan(kb_dir / "input" / "scan.pdf", text="7")

    result = convert_document(src, kb_dir)

    assert result.source_path is not None
    source = result.source_path.read_text(encoding="utf-8")
    assert "7" in source.splitlines()
    assert source.count("![image](images/scan/") == 2


@pytest.mark.parametrize("content", ["Да", "図", "![Plan of the harbour](plan.png)"])
def test_other_document_with_little_text_is_added(kb_dir, content):
    src = kb_dir / "raw" / "note.md"
    src.write_text(content, encoding="utf-8")

    result = convert_document(src, kb_dir)

    assert result.source_path is not None
    assert result.source_path.read_text(encoding="utf-8") == content
