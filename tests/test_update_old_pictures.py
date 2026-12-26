"""An updated document keeps only the pictures of its new version (#675).

The indexer and the model are stand-ins; the conversion, the picture
extraction and the add pipeline are real.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest

from openkb.cli import add_single_file
from openkb.images import convert_pdf_to_pages
from openkb.indexer import IndexResult, _write_long_doc_artifacts

SHORT, LONG = 4, 26
LENGTHS = [
    pytest.param(SHORT, SHORT, id="short"),
    pytest.param(LONG, LONG, id="long"),
    pytest.param(LONG, SHORT, id="long-to-short"),
    pytest.param(SHORT, LONG, id="short-to-long"),
]


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return kb


def _write_pdf(path: Path, pages: int, pictures: int, shade: int) -> None:
    """A PDF with a picture on each of its first ``pictures`` pages."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 64, 64), False)
    pix.clear_with(shade)
    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            page = doc.new_page()
            page.insert_text((72, 72), f"shade {shade} page {number}")
            if number <= pictures:
                page.insert_image(pymupdf.Rect(100, 100, 300, 300), pixmap=pix)
        doc.save(str(path))


def _fake_index(raw_path: Path, kb_dir: Path, doc_name: str) -> IndexResult:
    images_dir = kb_dir / "wiki" / "sources" / "images" / doc_name
    pages = convert_pdf_to_pages(raw_path, doc_name, images_dir)
    _write_long_doc_artifacts({"structure": []}, pages, doc_name, "doc-id", kb_dir)
    return IndexResult(doc_id="doc-id", description="", tree={"structure": []})


@pytest.fixture(autouse=True)
def stand_ins():
    with (
        patch("openkb.indexer.index_long_document", side_effect=_fake_index),
        patch("openkb.agent.compiler.compile_long_doc", return_value=None) as long_compile,
        patch("openkb.agent.compiler.compile_short_doc", return_value=None) as short_compile,
        patch("openkb.cli._setup_llm_key"),
        patch("openkb.cli.time.sleep"),
    ):
        yield long_compile, short_compile


def _pictures(kb: Path) -> dict[str, bytes]:
    folder = kb / "wiki" / "sources" / "images" / "report"
    return {p.name: p.read_bytes() for p in folder.glob("*")}


@pytest.mark.parametrize(("before", "after"), LENGTHS)
@pytest.mark.parametrize("kept", [1, 0], ids=["one-picture-left", "no-pictures-left"])
def test_update_removes_the_pictures_the_new_version_lacks(tmp_path, before, after, kept):
    kb = _kb(tmp_path)
    pdf = tmp_path / "report.pdf"
    _write_pdf(pdf, before, pictures=2, shade=60)
    assert add_single_file(pdf, kb) == "added"
    old = _pictures(kb)
    assert sorted(old) == ["p1_img1.png", "p2_img2.png"]

    _write_pdf(pdf, after, pictures=kept, shade=200)
    assert add_single_file(pdf, kb) == "added"

    new = _pictures(kb)
    assert sorted(new) == ["p1_img1.png"][:kept]
    if kept:
        assert new["p1_img1.png"] != old["p1_img1.png"]


@pytest.mark.parametrize(("before", "after"), LENGTHS)
def test_failed_update_keeps_the_old_pictures(tmp_path, stand_ins, before, after):
    kb = _kb(tmp_path)
    pdf = tmp_path / "report.pdf"
    _write_pdf(pdf, before, pictures=2, shade=60)
    assert add_single_file(pdf, kb) == "added"
    old = _pictures(kb)
    for compile_stand_in in stand_ins:
        compile_stand_in.side_effect = RuntimeError("boom")

    _write_pdf(pdf, after, pictures=1, shade=200)
    assert add_single_file(pdf, kb) == "failed"

    assert _pictures(kb) == old
