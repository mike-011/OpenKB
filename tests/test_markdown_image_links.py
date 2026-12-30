"""Pictures next to a document are copied for every common form of link (#556)."""

from __future__ import annotations

import base64
import time
import tracemalloc

import pytest

from openkb.converter import convert_document
from openkb.images import copy_relative_images

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "doc-folder"
    path.mkdir()
    for name in ("pic.png", "my pic.png", "pic(1).png"):
        (path / name).write_bytes(PNG)
    return path


def _copy(markdown, folder, tmp_path):
    return copy_relative_images(markdown, folder, "doc", tmp_path / "out")


def _add(kb_dir, folder, name, text):
    src = folder / name
    src.write_text(text, encoding="utf-8")
    result = convert_document(src, kb_dir)
    images = kb_dir / "wiki" / "sources" / "images" / result.doc_name
    copied = sorted(p.name for p in images.iterdir())
    return result.source_path.read_text(encoding="utf-8"), copied


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("![a](pic.png)", "![a](images/doc/pic.png)"),
        ("![a](my%20pic.png)", "![a](images/doc/my_pic.png)"),
        ("![a](my pic.png)", "![a](images/doc/my_pic.png)"),
        ('![a](pic.png "Title")', '![a](images/doc/pic.png "Title")'),
        ("![a](pic.png 'Title')", "![a](images/doc/pic.png 'Title')"),
        ("![a](pic.png (Title))", "![a](images/doc/pic.png (Title))"),
        ('![a](pic.png "T \\"q\\"")', '![a](images/doc/pic.png "T \\"q\\"")'),
        ("![a](<my pic.png>)", "![a](images/doc/my_pic.png)"),
        ('![a](<my pic.png> "Title")', '![a](images/doc/my_pic.png "Title")'),
        ("![a](pic(1).png)", "![a](images/doc/pic_1_.png)"),
    ],
)
def test_link_form_copies_the_picture(folder, tmp_path, link, expected):
    assert _copy(f"see {link} (here)", folder, tmp_path) == f"see {expected} (here)"
    assert [p.read_bytes() for p in (tmp_path / "out").iterdir()] == [PNG]


@pytest.mark.parametrize(
    "example",
    ["```\n{}\n```\n", "~~~md\n{}\n~~~\n", "text `{}` text\n", "``a ` {}``\n", "```\n{}\n"],
    ids=["fence", "tilde fence", "code span", "long code span", "fence without an end"],
)
def test_a_link_in_code_is_an_example_and_stays(folder, tmp_path, example):
    code = example.format("![a](pic.png)")
    text = f"![a](pic.png)\n\n{code}"
    assert _copy(text, folder, tmp_path) == f"![a](images/doc/pic.png)\n\n{code}"


@pytest.mark.parametrize(
    "example",
    [
        "> ```\n> {}\n> ```\n",
        ">> ~~~ md\n>> {}\n>> ```\n>> ~~~\n",
        "> ```\n> {}\n",
        "a \\\\`{}` b\n",
    ],
)
def test_code_in_a_quote_and_after_a_backslash(folder, tmp_path, example):
    """The example stays, and the picture after it is found (#1129)."""
    link = "![a](pic.png)"
    text = example.format(link)
    done = _copy(text + "\n" + link, folder, tmp_path)
    assert done.startswith(text)
    assert link not in done.removeprefix(text)


@pytest.mark.parametrize("text", ["a \\` {} \\` b", "> ```\n> x\n> ```\n> {}", "> {}"])
def test_a_picture_next_to_backticks_is_copied(folder, tmp_path, text):
    link = "![a](pic.png)"
    assert link not in _copy(text.format(link), folder, tmp_path)


@pytest.mark.parametrize("name", ["photo.jfif", "photo.JPE"])
def test_other_suffixes_of_a_jpeg_are_pictures(folder, tmp_path, name):
    (folder / name).write_bytes(PNG)
    assert _copy(f"![a]({name})", folder, tmp_path) == f"![a](images/doc/{name})"


def test_percent_sign_in_a_real_file_name(folder, tmp_path):
    (folder / "a%20b.png").write_bytes(PNG)
    assert _copy("![a](a%20b.png)", folder, tmp_path) == "![a](images/doc/a_20b.png)"


def test_names_that_become_equal_stay_apart(folder, tmp_path):
    (folder / "my_pic.png").write_bytes(PNG + b"2")
    out = _copy("![a](my_pic.png) ![b](<my pic.png>)", folder, tmp_path)
    assert out == "![a](images/doc/my_pic.png) ![b](images/doc/my_pic_1.png)"


@pytest.mark.parametrize("name", ["a.markdown", "a.md"])
def test_markdown_file_suffixes(kb_dir, folder, name):
    text, copied = _add(kb_dir, folder, name, "![a](pic.png)\n")
    assert copied == ["pic.png"]
    assert "](images/" in text


@pytest.mark.parametrize("name", ["page.html", "page.htm"])
def test_local_html_file(kb_dir, folder, name):
    html = '<p>x</p><img src="pic.png"><img src="my pic.png" title="T"><img src="pic(1).png">'
    text, copied = _add(kb_dir, folder, name, html)
    assert copied == ["my_pic.png", "pic.png", "pic_1_.png"]
    assert text.count("](images/") == 3


def test_html_does_not_copy_other_files_as_pictures(kb_dir, folder):
    (folder / "notes.txt").write_text("private", encoding="utf-8")
    text, copied = _add(kb_dir, folder, "page.html", '<p>x</p><img src="notes.txt">')
    assert copied == []
    assert "(notes.txt)" in text


def test_embedded_picture_does_not_overwrite_a_copied_one(kb_dir, folder):
    (folder / "img_001.png").write_bytes(PNG + b"file")
    html = '<p>x</p><img src="img_001.png"><img src="data:image/png;base64,iVBORw0KGgo=">'
    _, copied = _add(kb_dir, folder, "page.html", html)
    assert copied == ["file_img_001.png", "img_001.png"]


@pytest.mark.parametrize("target", ["sub", "a" * 300 + ".png", "..%00.png", "sub/", "."], ids=repr)
def test_unusable_link_is_left_and_document_is_added(kb_dir, folder, target):
    (folder / "sub").mkdir()
    text, copied = _add(kb_dir, folder, "a.md", f"![a]({target})\n![b](pic.png)\n")
    assert f"![a]({target})" in text
    assert copied == ["pic.png"]


def test_picture_that_cannot_be_read_is_left(folder, tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError("no")

    monkeypatch.setattr("openkb.images.shutil.copy2", refuse)
    assert _copy("![a](pic.png)", folder, tmp_path) == "![a](pic.png)"


@pytest.mark.parametrize(
    "link",
    [
        "![a](../secret.png)",
        "![a](%2E%2E/secret.png)",
        "![a](..%2Fsecret.png)",
        "![a](<../secret.png>)",
        '![a](../secret.png "T")',
        "![a](link.png)",
    ],
)
def test_picture_outside_the_folder_is_not_copied(folder, tmp_path, link):
    (tmp_path / "secret.png").write_bytes(PNG)
    (folder / "link.png").symlink_to(tmp_path / "secret.png")
    assert _copy(link, folder, tmp_path) == link
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("link", ["![a](<http://x.example/a.png>)", "![a]( https://x.example/a )"])
def test_web_address_is_left(folder, tmp_path, caplog, link):
    assert _copy(link, folder, tmp_path) == link
    assert not caplog.records


@pytest.mark.parametrize(
    "text",
    ["![a](" + " " * 50_000, "![a](x" + " " * 50_000, "![a](x" + ' "' * 5_000, "![a](x " * 5_000],
    ids=["spaces", "name-spaces", "quotes", "repeated"],
)
def test_broken_link_is_read_quickly(folder, tmp_path, text):
    start = time.perf_counter()
    assert _copy(text, folder, tmp_path) == text
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("form", ["![a]({})", "![a](<{}>)", "![a]( {} )"])
def test_large_embedded_picture_is_not_scanned_as_a_file_path(folder, tmp_path, form):
    big = base64.b64encode(bytes(3_000_000)).decode()
    text = form.format(f"data:image/png;base64,{big}")
    tracemalloc.start()
    try:
        assert _copy(text, folder, tmp_path) == text
        assert tracemalloc.get_traced_memory()[1] < 100_000_000
    finally:
        tracemalloc.stop()
