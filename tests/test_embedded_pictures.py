"""Embedded base64 pictures end as files, not as letters in the text (#552)."""

from __future__ import annotations

import base64
import logging
import tracemalloc

import pytest

from openkb.converter import convert_document
from openkb.images import copy_relative_images, extract_base64_images

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(90))
B64 = base64.b64encode(PNG).decode()
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
SVG64 = base64.b64encode(SVG).decode()
URI = f"data:image/png;base64,{B64}"


def _add(kb_dir, tmp_path, name, text):
    src = tmp_path / name
    src.write_text(text, encoding="utf-8")
    result = convert_document(src, kb_dir)
    images = kb_dir / "wiki" / "sources" / "images" / result.doc_name
    files = {p.name: p.read_bytes() for p in images.iterdir()}
    return result.source_path.read_text(encoding="utf-8"), files


def _extract(tmp_path, markdown):
    images = tmp_path / "images"
    result = extract_base64_images(markdown, "doc", images)
    files = {p.name: p.read_bytes() for p in images.iterdir()} if images.is_dir() else {}
    return result, files


def test_markdown_file_with_inline_picture(kb_dir, tmp_path):
    text, files = _add(kb_dir, tmp_path, "note.md", f"before ![a]({URI}) after\n")
    assert text == "before ![a](images/note/img_001.png) after\n"
    assert files == {"img_001.png": PNG}


def test_markdown_file_exported_from_google_docs(kb_dir, tmp_path):
    md = f"![][image1]\n\ntext\n\n[image1]: <{URI}>\n"
    text, files = _add(kb_dir, tmp_path, "gdoc.md", md)
    assert text == "![][image1]\n\ntext\n\n[image1]: images/gdoc/img_001.png\n"
    assert files == {"img_001.png": PNG}


@pytest.mark.parametrize(
    "html",
    [
        f'<p>x</p><img alt="a" src="data:image/png;base64,{B64[:40]}\n{B64[40:]}">',
        '<p>x</p><img alt="a" src="data:image/png;base64,'
        f'\r\n    {B64[:40]}\r\n    {B64[40:]}\r\n">',
        f'<p>x</p><table><tr><td><img alt="a" src="data:image/png;base64,{B64[:40]}\n{B64[40:]}">'
        "</td></tr></table>",
    ],
    ids=["wrapped", "indented", "table cell"],
)
def test_html_with_wrapped_base64(kb_dir, tmp_path, html):
    text, files = _add(kb_dir, tmp_path, "page.html", html)
    assert "![a](images/page/img_001.png)" in text
    assert B64[:20] not in text
    assert files == {"img_001.png": PNG}


def test_html_svg_with_charset(kb_dir, tmp_path):
    html = (
        f'<p>x</p><img alt="s" title="T (1)" src="data:image/svg+xml;charset=utf-8;base64,{SVG64}">'
    )
    text, files = _add(kb_dir, tmp_path, "page.html", html)
    assert '![s](images/page/img_001.svg "T (1)")' in text
    assert files == {"img_001.svg": SVG}


@pytest.mark.parametrize(
    "link",
    [
        f"![a]({URI} 'title')",
        f"![a](<{URI}>)",
        f"![a](data:image/png;base64,{B64.rstrip('=')})",
        f"![a](DATA:image/PNG;BASE64,{B64})",
    ],
    ids=["title", "angle brackets", "no padding", "upper case"],
)
def test_other_forms_of_a_good_picture(tmp_path, link):
    result, files = _extract(tmp_path, link)
    assert result.startswith("![a](images/doc/img_001.png")
    assert files == {"img_001.png": PNG}


@pytest.mark.parametrize(
    "link",
    [
        "![a](data:image/png;base64,NOT_VALID!!!)",
        "![a](data:image/png;base64,)",
        "![a](data:image/png;base64,abcde)",
    ],
    ids=["junk", "empty", "truncated"],
)
def test_bad_picture_is_removed_with_a_warning(tmp_path, caplog, link):
    with caplog.at_level(logging.WARNING, logger="openkb.images"):
        result, files = _extract(tmp_path, f"before {link} after")
    assert result == "before  after"
    assert files == {}
    assert "decode" in caplog.text


def test_bad_reference_picture_is_removed_with_its_uses(tmp_path, caplog):
    md = (
        "A ![x][Image1] B ![image1][] C ![image1] D ![keep][other]\n\n"
        "[image1]: <data:image/png;base64,!!!>\n"
        "[other]: other.png\n"
    )
    with caplog.at_level(logging.WARNING, logger="openkb.images"):
        result, files = _extract(tmp_path, md)
    assert result == "A  B  C  D ![keep][other]\n\n[other]: other.png\n"
    assert files == {}
    assert "decode" in caplog.text


@pytest.mark.parametrize(
    "md",
    [
        "```md\n![a](data:image/png;base64,...)\n```\n",
        "~~~\n[image1]: <data:image/png;base64,...>\n~~~\n",
        "Write `![a](data:image/png;base64,...)` to embed.\n",
    ],
    ids=["fence", "tilde fence", "inline code"],
)
def test_examples_in_code_are_not_touched(tmp_path, md):
    result, files = _extract(tmp_path, md)
    assert result == md
    assert files == {}


def test_link_that_is_not_closed_keeps_the_text(tmp_path):
    md = "![a](data:image/png;base64,AAAA\n\nA list:\n\n1) first\n"
    assert _extract(tmp_path, md)[0] == md


def test_large_picture_is_not_scanned_as_a_file_path(tmp_path):
    big = base64.b64encode(bytes(3_000_000)).decode()
    md = f"![a](data:image/png;base64,{big})"
    tracemalloc.start()
    try:
        assert copy_relative_images(md, tmp_path, "doc", tmp_path / "images") == md
        assert tracemalloc.get_traced_memory()[1] < 100_000_000
    finally:
        tracemalloc.stop()
