"""Pictures embedded with an HTML ``img`` tag end as files (#669)."""

from __future__ import annotations

import base64
import logging
import time

import pytest

from openkb.converter import convert_document
from openkb.images import extract_base64_images

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(90))
B64 = base64.b64encode(PNG).decode()
URI = f"data:image/png;base64,{B64}"


def _extract(tmp_path, markdown):
    images = tmp_path / "images"
    result = extract_base64_images(markdown, "doc", images)
    files = {p.name: p.read_bytes() for p in images.iterdir()} if images.is_dir() else {}
    return result, files


@pytest.mark.parametrize(
    "tag",
    [
        f'<img src="{URI}">',
        f"<img src='{URI}'>",
        f"<img src={URI}>",
        f'<img class="a b" width=10 src="{URI}" loading="lazy" hidden />',
        f'<IMG SRC="DATA:image/PNG;BASE64,{B64}">',
        f'<img\n  width="10"\n  src="{URI}"\n>',
        f'<img\r\nsrc =\r\n"data:image/png;base64,\r\n{B64[:40]}\r\n{B64[40:]}">',
        f'<img data-src="x.png" src="{URI}"/>',
        f'<img width="1"src="{URI}">',
    ],
    ids=[
        "double quotes",
        "single quotes",
        "no quotes",
        "other attributes",
        "upper case",
        "split over lines",
        "wrapped base64",
        "data-src first",
        "no space",
    ],
)
def test_img_tag_becomes_a_link_to_a_file(tmp_path, tag):
    result, files = _extract(tmp_path, f"before {tag} after")
    assert result == "before ![](images/doc/img_001.png) after"
    assert files == {"img_001.png": PNG}


def test_alt_and_title_are_kept(tmp_path):
    tag = f"""<img alt='A [1] &amp; >\nb' title='say "hi"' src="{URI}">"""
    result, _ = _extract(tmp_path, tag)
    assert result == '![A (1) & > b](images/doc/img_001.png "say \\"hi\\"")'


def test_markdown_file_with_img_tags(kb_dir, tmp_path):
    src = tmp_path / "note.md"
    src.write_text(
        f'Two pictures.\n![a]({URI})\n<p align="center"><img src="{URI}"></p>\n', encoding="utf-8"
    )
    result = convert_document(src, kb_dir)
    assert result.source_path.read_text(encoding="utf-8") == (
        "Two pictures.\n![a](images/note/img_001.png)\n"
        '<p align="center">![](images/note/img_002.png)</p>\n'
    )


@pytest.mark.parametrize("data", ["NOT_VALID!!!", "", "abcde"], ids=["junk", "empty", "short"])
def test_bad_picture_is_removed_with_a_warning(tmp_path, caplog, data):
    tag = f'<img alt="x" src="data:image/png;base64,{data}">'
    with caplog.at_level(logging.WARNING, logger="openkb.images"):
        result, files = _extract(tmp_path, f"before {tag} after")
    assert result == "before  after"
    assert files == {}
    assert "decode" in caplog.text


@pytest.mark.parametrize(
    "md",
    [
        f'```html\n<img src="{URI}">\n```\n',
        f'~~~\n<img\nsrc="{URI}">\n~~~\n',
        f'Write `<img src="{URI}">` to embed.\n',
        '<img src="picture.png"> <img src="http://x.example/a.png">\n',
        f'<img data-src="{URI}"> <imgx src="{URI}">\n',
        f'<img alt="{URI}">\n',
        f'<img src="{URI}\n\nThe tag is not closed.\n',
    ],
    ids=["fence", "tilde fence", "code span", "file and web", "other names", "alt", "open"],
)
def test_text_that_is_not_an_embedded_picture_stays(tmp_path, md):
    result, files = _extract(tmp_path, md)
    assert result == md
    assert files == {}


@pytest.mark.parametrize(
    "piece",
    ["<img ", '<img a="', "<img src='data:image/png;base64,"],
    ids=["tag", "quoted", "src"],
)
def test_long_broken_tags_are_read_quickly(tmp_path, piece):
    text = piece * 40_000
    start = time.perf_counter()
    assert extract_base64_images(text, "doc", tmp_path / "images") == text
    assert time.perf_counter() - start < 10


def test_backtick_in_alt_leaves_base64(tmp_path):
    """A backtick in alt text can pair with the next one, forming a code span."""
    b64 = base64.b64encode(PNG).decode()
    # The backtick in alt pairs with the next one, forming a code span.
    md = 'x <img src="x.png" alt="key `"> ![e](data:image/png;base64,' + b64 + ") and `code` "
    result, files = _extract(tmp_path, md)
    # The img tag must be handled (base64 extracted), not mistaken for code.
    assert "data:image/png;base64," not in result
    assert files


def test_doubly_src_replaces_all(tmp_path):
    """A tag with two src: the second base64 must not stay."""
    b64 = base64.b64encode(PNG).decode()
    uri = f"data:image/png;base64,{b64}"
    md = f'<img width="10" src="{uri}" src="{uri}">'
    result, files = _extract(tmp_path, md)
    # No raw base64 should remain; all src attributes are replaced.
    assert "data:image/png;base64," not in result


def test_tag_split_across_quote_lines(tmp_path):
    """A tag over several lines inside a > quote loses alt text."""
    b64 = base64.b64encode(PNG).decode()
    uri = f"data:image/png;base64,{b64}"
    md = '> <img alt="p1"\n> src="' + uri + '" >'
    result, files = _extract(tmp_path, md)
    # The alt should not be lost.
    assert "p1" in result


def test_tag_with_many_slashes_is_read_quickly(tmp_path):
    text = "<img a=" + "/a=" * 40_000
    start = time.perf_counter()
    assert extract_base64_images(text, "doc", tmp_path / "images") == text
    assert time.perf_counter() - start < 10
