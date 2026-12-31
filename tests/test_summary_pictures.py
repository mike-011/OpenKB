"""Pictures of a long PDF stand on its summary page (#514)."""

from __future__ import annotations

import asyncio
import json

import pymupdf
import pytest

from openkb import summary_pictures
from openkb.agent import compiler
from openkb.agent.tools import read_wiki_image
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


def test_a_picture_that_comes_twice_is_shown_once(write):
    text = write([_picture(10)], [], [_picture(10)], [])
    assert _under(text) == {"Book": [], "Start": ["Page 1"], "End": []}


def test_a_path_out_of_the_pictures_is_left_out(tmp_path):
    outside = tmp_path / "photo.png"
    outside.write_bytes(_picture(10))
    paths = ["../photo.png", str(outside), "sources/images/\0.png", "sources/images/none.png"]
    pages = [{"page": 1, "images": [{"path": path} for path in paths]}]
    assert summary_pictures._worth_showing(pages, tmp_path / "wiki") == []


def test_the_model_can_open_a_picture_by_the_path_on_the_page(write, kb_dir):
    text = write([_picture(10)], [], [], [])
    path = text.split("](")[1].split(")")[0]
    assert path.startswith("../sources/images/")
    wiki = str(kb_dir / "wiki")
    assert read_wiki_image(path, wiki)["type"] == "image"
    (kb_dir / "secret.png").write_bytes(_picture(20))
    for other in ("../../secret.png", "../../../secret.png", str(kb_dir / "secret.png")):
        assert "Access denied" in read_wiki_image(other, wiki)["text"]


def test_adding_a_document_costs_the_same_with_pictures(write, kb_dir, monkeypatch):
    """The links are in no request, and they do not count for ``context_length``."""
    write([_picture(10)], [], [], [_picture(20)])
    page = kb_dir / "wiki" / "summaries" / "book.md"
    sent: list[str] = []

    def first_request(model, messages, *args, **kwargs):
        sent.append(json.dumps(messages))
        raise InterruptedError

    counted: list[str] = []
    monkeypatch.setattr(compiler, "_llm_call_whole", first_request)
    monkeypatch.setattr(
        compiler.litellm, "token_counter", lambda model, text="", **kw: counted.append(text) or 1
    )
    (kb_dir / ".openkb" / "config.yaml").write_text("context_length: 9000\n", encoding="utf-8")
    with pytest.raises(InterruptedError):
        asyncio.run(compiler.compile_long_doc("book", page, "id", kb_dir, "openai/x"))
    assert "One." in sent[0] and "images/book" not in sent[0]
    assert counted and not any("images/book" in text for text in counted)
