"""Pictures of a long PDF stand on its summary page (#514)."""

from __future__ import annotations

import pymupdf
import pytest

from openkb import summary_pictures
from openkb.indexer import _convert_pdf_to_pages, _write_long_doc_artifacts
from openkb.lint import find_missing_pictures
from openkb.summary_pictures import without_pictures

TREE = {
    "structure": [
        {
            "title": "Book",
            "start_index": 1,
            "end_index": 4,
            "summary": "All.",
            "nodes": [
                {"title": "Start", "start_index": 1, "end_index": 2, "summary": "One."},
                {"title": "End", "start_index": 2, "end_index": 3, "summary": "Two."},
            ],
        }
    ]
}


def _picture(shade: int, size: int = 200) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, size))
    pix.clear_with(shade)
    return pix.tobytes("png")


@pytest.fixture
def write(kb_dir, tmp_path):
    """Make a real PDF with these pictures on its pages; return the summary page."""

    def make(*pages: list[bytes]) -> str:
        with pymupdf.open() as doc:
            for pictures in pages:
                page = doc.new_page()
                page.insert_text((50, 50), "Text")
                for n, picture in enumerate(pictures):
                    page.insert_image(
                        pymupdf.Rect(50, 70 + n * 100, 140, 160 + n * 100), stream=picture
                    )
            doc.save(tmp_path / "book.pdf")
        images = kb_dir / "wiki" / "sources" / "images" / "book"
        read = _convert_pdf_to_pages(tmp_path / "book.pdf", "book", images)
        summary = _write_long_doc_artifacts(TREE, read, "book", "id", kb_dir)
        text = summary.read_text(encoding="utf-8")
        assert find_missing_pictures(kb_dir / "wiki", {summary: text}) == []
        return text

    return make


def _under(text: str) -> dict[str, list[str]]:
    """``{heading: [the texts of its pictures]}``."""
    found: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line.startswith("#"):
            found[title := line.strip("# ").split(" (")[0]] = []
        elif line.startswith("!["):
            found[title].append(line[2 : line.index("]")])
    return found


def test_each_picture_stands_under_its_smallest_chapter(write):
    text = write([_picture(10)], [], [_picture(20), _picture(30)], [_picture(40)])
    assert _under(text) == {"Book": ["Page 4"], "Start": ["Page 1"], "End": ["Page 3", "Page 3"]}
    assert "![Page 1](../sources/images/book/p1_img1.png)" in text


def test_icons_and_repeated_pictures_are_left_out(write):
    logo = _picture(1)
    text = write([logo, _picture(2, 60)], [logo], [logo, _picture(3)])
    assert _under(text) == {"Book": [], "Start": [], "End": ["Page 3"]}


def test_a_page_stays_a_summary(write, monkeypatch):
    pages = [[_picture(p * 10 + n) for n in range(5)] for p in range(1, 5)]
    assert {k: len(v) for k, v in _under(write(*pages)).items()} == {
        "Book": 3,
        "Start": 3,
        "End": 3,
    }
    monkeypatch.setattr(summary_pictures, "PER_DOCUMENT", 4)
    few = {k: len(v) for k, v in _under(write(*pages)).items()}
    assert sum(few.values()) == 4 and min(few.values()) >= 1


def test_the_model_gets_the_page_as_before(write):
    plain, shown = write([], [], [], []), write([_picture(10)], [], [], [_picture(20)])
    assert shown != plain and without_pictures(shown) == plain
