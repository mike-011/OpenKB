"""Code blocks are found with the lists, quotes and notes around them (#1160)."""

from __future__ import annotations

import pytest

from openkb.images import copy_relative_images
from openkb.markdown_code import change_outside_code, code_blocks


def _code(text: str) -> list[int]:
    """The numbers of the code lines of *text*, counted from 0."""
    blocks = list(code_blocks(text))
    lines, at = [], 0
    for number, line in enumerate(text.split("\n")):
        if any(start <= at < end for start, end in blocks):
            lines.append(number)
        at += len(line) + 1
    return lines


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("1. ```\n   x\n   ```\ntext", [0, 1, 2]),
        ("- a\n- ~~~ md\n  ```\n  ~~~\n\ntext", [1, 2, 3]),
        ("- > ```\n  > x\n  > ```\ntext", [0, 1, 2]),
        ("- ```\n  x\ntext", [0, 1]),  # the fence ends with its item
        ("> > ```\n> > x\n> text", [0, 1]),  # and with its quote
        ("> ```\n\ntext", [0]),
        (">     ```\n>\n> text", [0]),  # indented code, not a fence
        ("-     x\n  text", [0]),
        ("```\nx\n````\ntext", [0, 1, 2]),
        ("````\n```\n````\ntext", [0, 1, 2]),
        ("```\n~~~\n", [0, 1]),
        ("``` a`b\ntext", []),
        ("text\n    text", []),
        ("> text\n    text", []),
        ("> text\n```\nx\n```", [1, 2, 3]),
        ("Title\n-\n    x", [2]),
        ("text\n2. text\n\n    x", [3]),  # 2. does not begin a list in a paragraph
        ("1. a\n2. b\n\n    text", []),
        ("!!! note\n\n    ```\n    x\n    ```\n    text", [2, 3, 4]),
        ("[^1]: text\n\n    text\n\n        x", [4]),
        ("```\r\nx\r\n```\r\ntext", [0, 1, 2]),
        ('<p\n  align="center"\n>\n    <img src="a.png">\n</p>', []),
        ("<div>\n    <b>\n\n    x\n</div>", [3]),  # a blank line ends the block
        ("<pre>\n\n    x\n</pre>\n\n    y", [5]),
        ("<!-- a\n\n```\n-->\n\n    y", [5]),
        ("- <div>\n    ```\n```\nx", [2, 3]),  # it ends with its list item
        ("<custom-tag>\n    x\n\n    y", [3]),
        ("text\n<b>\n```\nx", [2, 3]),  # in a paragraph such a tag begins nothing
        ("", []),
    ],
)
def test_code_lines(text, code):
    assert _code(text) == code


@pytest.mark.parametrize(
    "before",
    [
        "1. ```\n   ![a](pic.png)\n   ```\n\n",
        "> > ```\n> > ![a](pic.png)\n> ",
        ">     ```\n>\n> ",
    ],
    ids=["list marker line", "inner quote ends", "backticks in indented code"],
)
def test_the_picture_after_the_code_is_copied(tmp_path, before):
    (tmp_path / "pic.png").write_bytes(b"png")
    done = copy_relative_images(before + "![a](pic.png)", tmp_path, "doc", tmp_path / "out")
    assert done == before + "![a](images/doc/pic.png)"


@pytest.mark.parametrize("before", ['<p\n  align="center"\n>\n    ', "- ```\n  x\n  ```\n- "])
def test_a_linked_file_in_an_html_tag_is_copied(tmp_path, before):
    (tmp_path / "pic.png").write_bytes(b"png")
    text = before + '<img src="pic.png" alt="a">\n'
    done = copy_relative_images(text, tmp_path, "doc", tmp_path / "out")
    assert done == before + "![a](images/doc/pic.png)\n"


def test_only_the_text_between_the_blocks_is_changed():
    assert change_outside_code("a\n```\na\n```\na\n\n    a\na", str.upper) == (
        "A\n```\na\n```\nA\n\n    a\nA"
    )
