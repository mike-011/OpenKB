"""Picture handling stays safe on unusual documents (#682)."""

from __future__ import annotations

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
