"""Picture handling stays safe on unusual documents (#682)."""

from __future__ import annotations

import base64
import logging
import time

import pytest

from openkb.images import copy_relative_images, extract_base64_images


@pytest.mark.parametrize("piece", ["![ ", "![a][ "], ids=["alt", "label"])
def test_picture_search_is_quick_on_long_broken_input(tmp_path, piece):
    text = piece * 40_000
    # A broken definition makes the search for its uses run as well.
    definition = "\n\n[a]: <data:image/png;base64,!!!>\n"
    images = tmp_path / "images"
    start = time.perf_counter()
    assert copy_relative_images(text, tmp_path, "doc", images) == text
    assert extract_base64_images(text + definition, "doc", images) == text + "\n\n"
    assert time.perf_counter() - start < 10


PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(90))
B64 = base64.b64encode(PNG).decode()


def test_picture_type_from_the_document_does_not_become_a_suffix(tmp_path, caplog):
    images = tmp_path / "images"
    types = ["x.y", "exe", "html", "a" * 300]
    markdown = " ".join(f"![a](data:image/{kind};base64,{B64})" for kind in types)
    markdown += f' <img src="data:image/php;base64,{B64}">![ok](data:image/PNG;base64,{B64})'
    with caplog.at_level(logging.WARNING, logger="openkb.images"):
        result = extract_base64_images(markdown, "doc", images)
    assert result.strip() == "![ok](images/doc/img_001.png)"
    assert [p.name for p in images.iterdir()] == ["img_001.png"]
    assert "exe" in caplog.text
    # A type with a slash is not read as a picture at all, so nothing is written.
    slash = f"![a](data:image/x/../../q;base64,{B64})"
    assert extract_base64_images(slash, "doc", images) == slash
    assert [p.name for p in images.iterdir()] == ["img_001.png"]


@pytest.mark.parametrize("name", [".env", "notes.txt", "link.png"])
def test_picture_link_copies_only_picture_files(tmp_path, name):
    (tmp_path / ".env").write_text("KEY=1", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("private", encoding="utf-8")
    (tmp_path / "link.png").symlink_to(tmp_path / ".env")
    (tmp_path / "pic.PNG").write_bytes(PNG)
    out = tmp_path / "out"
    result = copy_relative_images(f"![x]({name}) ![p](pic.PNG)", tmp_path, "doc", out)
    assert result == f"![x]({name}) ![p](images/doc/pic.PNG)"
    assert [p.name for p in out.iterdir()] == ["pic.PNG"]


@pytest.mark.parametrize(
    ("kind", "suffix"),
    [("x-icon", "ico"), ("vnd.microsoft.icon", "ico"), ("x-ms-bmp", "bmp"), ("heic", "heic")],
)
def test_embedded_picture_kind_is_kept(tmp_path, kind, suffix):
    markdown = f"![a](data:image/{kind};base64,{B64})"
    result = extract_base64_images(markdown, "doc", tmp_path / "images")
    assert result == f"![a](images/doc/img_001.{suffix})"


@pytest.mark.parametrize("name", ["a.emf", "a.WMF", "a.ico", "a.jfif", "a.heic"])
def test_linked_picture_kind_is_copied(tmp_path, name):
    (tmp_path / name).write_bytes(PNG)
    result = copy_relative_images(f"![a]({name})", tmp_path, "doc", tmp_path / "out")
    assert result == f"![a](images/doc/{name})"
