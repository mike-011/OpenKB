"""A crafted picture link of many million characters does not use up the memory (#892)."""

from __future__ import annotations

import base64
import tracemalloc

import pytest

from openkb.images import copy_relative_images, extract_base64_images

SIZE = 2_000_000
LONG = "A" * SIZE
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
LIMIT = 100_000_000  # the old patterns needed 230 to 480 MB for each of these texts


def _peak(function, *args) -> tuple[str, int]:
    tracemalloc.start()
    try:
        return function(*args), tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


FORMS = {
    "plain": f"![a]({LONG})",
    "angle brackets": f"![a](<{LONG}>)",
    "data in capitals": f"![a](DATA:image/png;base64,{LONG})",
    "parentheses": f"![a](({LONG}))",
    "many parentheses": "![a](" + "(a)" * (SIZE // 3) + ")",
    "words": "![a](" + "їжак " * (SIZE // 5) + ")",
    "double quotes": f'![a](x.png "{LONG}")',
    "single quotes": f"![a](x.png '{LONG}')",
    "title in parentheses": f"![a](x.png ({LONG}))",
    "escaped title": '![a](x.png "' + "\\a" * (SIZE // 2) + '")',
    "not closed": f"![a]({LONG}",
}


@pytest.mark.parametrize("text", FORMS.values(), ids=FORMS.keys())
def test_a_long_link_is_left_alone_and_takes_little_memory(tmp_path, text, caplog):
    result, peak = _peak(copy_relative_images, text, tmp_path, "doc", tmp_path / "out")

    assert result == text
    assert peak < LIMIT
    assert sum(len(record.getMessage()) for record in caplog.records) < 10_000


@pytest.mark.parametrize(
    "text",
    [
        "![a](data:image/png;base64," + "AAAA\n" * (SIZE // 5) + ")",
        "![a](data:image/png" + ";a" * (SIZE // 2) + ")",
    ],
    ids=["short lines", "parameters"],
)
def test_a_crafted_embedded_picture_takes_little_memory(tmp_path, text):
    assert _peak(extract_base64_images, text, "doc", tmp_path / "out")[1] < LIMIT


def test_a_long_path_that_exists_is_still_copied(tmp_path):
    folder = tmp_path.joinpath("doc", *["ї" * 100] * 5)
    folder.mkdir(parents=True)
    (folder / "фото (1).png").write_bytes(PNG)
    path = (folder / "фото (1).png").relative_to(tmp_path / "doc").as_posix()

    for link in (f"![a]({path})", f'![a](<{path}> "Їжак (1)")'):
        assert "images/doc/" in copy_relative_images(link, tmp_path / "doc", "doc", tmp_path / "o")
    assert [p.read_bytes() for p in (tmp_path / "o").iterdir()] == [PNG]


def test_a_picture_with_parameters_and_wrapped_lines_is_still_saved(tmp_path):
    data = base64.b64encode(PNG).decode()
    text = f'![a](data:image/png;name=a.png;x=1;base64,{data[:9]}\n  {data[9:]} "T")'

    assert 'images/doc/img_001.png "T")' in extract_base64_images(text, "doc", tmp_path / "o")
    assert (tmp_path / "o" / "img_001.png").read_bytes() == PNG
