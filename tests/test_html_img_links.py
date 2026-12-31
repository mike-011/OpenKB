"""Pictures that Markdown links with an HTML ``img`` tag are copied (#1166)."""

from __future__ import annotations

import logging
import re
import time

import pytest

from openkb.converter import convert_document
from openkb.images import copy_relative_images, extract_base64_images

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(90))


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "docs"
    (folder / "assets").mkdir(parents=True)
    for name in ("a.png", "my pic.png", "assets/схема.png"):
        (folder / name).write_bytes(PNG)
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    return folder


def _copy(folder, markdown):
    return copy_relative_images(markdown, folder, "doc", folder.parent / "out")


@pytest.mark.parametrize(
    ("tag", "link"),
    [
        ('<img src="a.png">', "![](images/doc/a.png)"),
        ("<IMG SRC=a.png width=600 />", "![](images/doc/a.png)"),
        ('<img\n  alt="The [1]\n plan"\n  src="./a.png"\n>', "![The (1) plan](images/doc/a.png)"),
        ('<img src="a.png" title=\'say "hi"\'>', '![](images/doc/a.png "say \\"hi\\"")'),
        ('<img src="my%20pic.png">', "![](images/doc/my_pic.png)"),
        ('<img src="my pic.png">', "![](images/doc/my_pic.png)"),
        ('<img src="assets/схема.png" alt="Схема">', "![Схема](images/doc/схема.png)"),
    ],
)
def test_the_file_is_copied_and_linked(folder, tag, link):
    assert _copy(folder, f"before {tag} after") == f"before {link} after"
    assert (folder.parent / "out" / link.split("doc/")[1].split(")")[0].split(" ")[0]).is_file()


@pytest.mark.parametrize(
    "text",
    [
        '<img src="https://example.org/a.png">',
        '<img src="//example.org/a.png">',
        '<img src="data:image/png;base64,QUJD">',
        '<img alt="no address">',
        '<img src="">',
        '<img src="notes.txt">',
        '`<img src="a.png">`',
        '```html\n<img src="a.png">\n```',
        'text\n\n    <img src="a.png">\n',
    ],
)
def test_other_tags_and_code_stay(folder, caplog, text):
    assert _copy(folder, text) == text
    assert not (folder.parent / "out").exists()
    assert not caplog.records


@pytest.mark.parametrize("src", ["gone.png", "../secret.png"])
def test_a_file_that_cannot_be_used_is_named(folder, caplog, src):
    (folder.parent / "secret.png").write_bytes(PNG)
    with caplog.at_level(logging.WARNING):
        assert _copy(folder, f'<img src="{src}">') == f'<img src="{src}">'
    assert src in caplog.text
    assert not (folder.parent / "out").exists()


def test_the_same_file_in_both_forms_is_copied_once(folder):
    result = _copy(folder, '![x](a.png) <img src="a.png" alt="y">')
    assert result == "![x](images/doc/a.png) ![y](images/doc/a.png)"
    assert [p.name for p in (folder.parent / "out").iterdir()] == ["a.png"]


def test_add_keeps_both_kinds_of_tags(kb_dir, folder):
    uri = "data:image/png;base64,iVBORw0KGgo="
    source = folder / "n.md"
    source.write_text(
        f'<p align="center"><img src="a.png" alt="plan"></p>\n\n<img src="{uri}">\n',
        encoding="utf-8",
    )
    text = convert_document(source, kb_dir).source_path.read_text(encoding="utf-8")
    assert "![plan](images/n/a.png)" in text and "![](images/n/img_001.png)" in text


@pytest.mark.parametrize("part", ["<img ", '<img src="', "<img src=a", '<img a="b" '])
def test_unfinished_tags_do_not_make_it_slow(folder, part):
    text = part * 20_000
    start = time.perf_counter()
    assert _copy(folder, text) == text
    assert time.perf_counter() - start < 5


_AFTER = "\n![b](my%20pic.png)\n> Увага: вимкніть живлення."
_UNCLOSED = [
    '<img src="{}" alt="схема"\n\nТиск не більше 5 бар.\n' + _AFTER,
    '<img src="{}" alt="схема"\nТиск не більше 5 бар.' + _AFTER,
    '<img src="{}" alt="plan"\nKeep the pressure low.' + _AFTER,
    '<img src="{}" alt="plan>\n\nKeep the pressure low.\n\nSay "' + _AFTER,
    '<img src="{}"' + _AFTER,
]


# Closed tags that look like the ones above.
_ODD = [
    '<img src="{}" alt="x" v-else> text',
    "<img src='{}' aria-hidden> text",
    "<img src={} alt=Plan A> text",
    '<img src="{}", loading> text',
    '<img src="{}" alt="A screenshot\n\nDescription automatically generated"> text',
    '<img схема="x" SRC = "{}"> text',
    "<img {{...props}} src='{}' /> text",
]
_SRC_RE = re.compile(r"""src\s*=\s*(["']?)\{\}\1""", re.IGNORECASE)


@pytest.mark.parametrize("text", _UNCLOSED + _ODD)
def test_a_doubtful_tag_keeps_its_text_and_gets_the_new_address(folder, caplog, text):
    """It may be a tag without its ">", and then the text after it must stay."""
    expected = _SRC_RE.sub('src="images/doc/a.png"', text).replace("{{", "{").replace("}}", "}")
    result = _copy(folder, text.format("a.png"))
    assert result == expected.replace("my%20pic.png", "images/doc/my_pic.png")
    copied = {"a.png", "my_pic.png"} if "my%20pic" in text else {"a.png"}
    assert {p.name for p in (folder.parent / "out").iterdir()} == copied
    assert not caplog.records


@pytest.mark.parametrize("text", _UNCLOSED + _ODD)
def test_a_doubtful_tag_leaves_no_embedded_picture_in_the_text(folder, text):
    uri = "data:image/png;base64,iVBORw0KGgo="
    result = extract_base64_images(
        text.format(uri).replace("my%20pic.png", uri), "doc", folder.parent / "out"
    )
    expected = _SRC_RE.sub('src="images/doc/img_001.png"', text)
    expected = expected.replace("{{", "{").replace("}}", "}")
    assert result == expected.replace("my%20pic.png", "images/doc/img_002.png")


def test_a_doubtful_tag_with_a_broken_picture_or_in_code(folder, caplog):
    broken = '<img src="data:image/png;base64,!" v-else>'
    assert extract_base64_images(broken, "doc", folder.parent / "out") == '<img src="" v-else>'
    assert "Failed to decode" in caplog.text
    code = 'text\n\n    <img src="a.png" v-else>\n\n`<img src="a.png" v-else>`'
    assert _copy(folder, code) == code
    code = 'Example:\n\n    <img src="a.png"\n         alt="x"\n\nText ![b](a.png)\n\n> note'
    assert _copy(folder, code) == code.replace("(a.png)", "(images/doc/a.png)")
    away = '<img src="https://example.org/a.png" v-else> ![b](a.png)'
    assert _copy(folder, away) == away.replace("(a.png)", "(images/doc/a.png)")


def test_with_an_odd_quote_it_is_no_tag_and_the_rest_is_still_read(folder):
    text = '<img src="a.png" alt="plan>\nKeep the "red" pressure low.' + _AFTER
    assert _copy(folder, text) == text.replace("my%20pic.png", "images/doc/my_pic.png")


def test_many_links_after_a_tag_that_is_not_closed(folder):
    result = _copy(folder, '<img src="a.png"\n' + "![b](a.png)\n" * 300 + ">")
    assert result.count("](images/doc/a.png)") == 300


@pytest.mark.parametrize("alt", ["a | b", "a &#124; b", r"a \| b"])
def test_a_line_in_the_alt_does_not_end_a_table_cell(folder, alt):
    assert _copy(folder, f'<img src="a.png" alt="{alt}">') == r"![a \| b](images/doc/a.png)"


def test_a_quote_in_the_file_name_is_replaced(folder):
    (folder / 'q"x.png').write_bytes(PNG)
    assert _copy(folder, "<img src='q\"x.png'>") == "![](images/doc/q_x.png)"
