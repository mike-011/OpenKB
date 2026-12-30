"""Picture examples in indented code blocks stay as they are (#704)."""

from __future__ import annotations

import base64
import time

import pytest

from openkb.images import copy_relative_images, extract_base64_images

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(90))
URI = f"data:image/png;base64,{base64.b64encode(PNG).decode()}"
EXAMPLE = "data:image/png;base64,..."


@pytest.mark.parametrize(
    "md",
    [
        f"text\n\n    ![a]({EXAMPLE})\n",
        f'text\n\n    <img src="{EXAMPLE}">\n',
        f"    ![a]({URI})\n",
        f"# Title\n    ![a]({URI})\n",
        f"text\n\n\t![a]({URI})\n",
        f"text\n\n    one\n\n    ![a]({URI})\n",
        f"- item\n\n      ![a]({URI})\n",
        f"1. item\n\n       ![a]({URI})\n",
        f"- item\n\ntext\n\n    ![a]({URI})\n",
        f"text\r\n\r\n    ![a]({URI})\r\n",
        f"```\ncode\n```\n    ![a]({URI})\n",
        f"!!! note\n\n        ![a]({URI})\n",
        f"[^1]: text\n\ntext\n\n    ![a]({URI})\n",
        "![a][b]\n\n[b]: <data:image/png;base64,!!!>\n\n    ![a][b]\n",
    ],
    ids=[
        "example",
        "img example",
        "first line",
        "after heading",
        "tab",
        "after blank inside",
        "code in list",
        "code in numbered list",
        "after a list",
        "windows line ends",
        "after fence",
        "code in a note",
        "after a footnote",
        "use of a bad definition",
    ],
)
def test_picture_in_indented_code_stays(tmp_path, md):
    result = extract_base64_images(md, "doc", tmp_path / "images")
    if "[b]:" in md:
        assert result.endswith("\n    ![a][b]\n")
    else:
        assert result == md
    assert not (tmp_path / "images").exists()


@pytest.mark.parametrize(
    "md",
    [
        "text\n    {}\n",
        "- item\n\n    {}\n",
        "- item\n    {}\n",
        "1. item\n\n    {}\n",
        "- a\n  - b\n\n      {}\n",
        "- item\nlazy line\n\n    {}\n",
        "- item\n\n  ```\n  code\n  ```\n\n    {}\n",
        "text\n\n   {}\n",
        "text\n\n!!! note\n\n    {}\n",
        '??? tip "Title"\n    text\n\n    {}\n',
        '=== "Tab"\n\n    {}\n',
        "[^1]: text\n\n    {}\n",
        "Term\n:   text\n\n    {}\n",
        "- item\n\n    !!! note\n\n        {}\n",
    ],
    ids=[
        "paragraph",
        "list continuation",
        "tight list",
        "numbered list",
        "nested list",
        "lazy line",
        "fence in list",
        "three spaces",
        "note",
        "folding note",
        "tab of a page",
        "footnote",
        "definition",
        "note in list",
    ],
)
@pytest.mark.parametrize("link", [f"![a]({URI})", f'<img src="{URI}">'], ids=["md", "img"])
def test_indented_text_that_is_not_code_is_still_read(tmp_path, md, link):
    result = extract_base64_images(md.format(link), "doc", tmp_path / "images")
    assert "](images/doc/img_001.png)" in result
    assert "base64" not in result


def test_file_link_in_indented_code_is_not_copied(tmp_path):
    (tmp_path / "pic.png").write_bytes(PNG)
    md = "text\n\n    ![a](pic.png)\n"
    assert copy_relative_images(md, tmp_path, "doc", tmp_path / "out") == md
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "text",
    ["- a\n" * 40_000, "- " * 40_000, "* " * 40_000 + "x", "    a\n\n" * 40_000, " " * 80_000],
    ids=["list", "markers", "stars", "code lines", "spaces"],
)
def test_search_for_code_is_quick(tmp_path, text):
    start = time.perf_counter()
    assert extract_base64_images(text, "doc", tmp_path / "images") == text
    assert time.perf_counter() - start < 10
