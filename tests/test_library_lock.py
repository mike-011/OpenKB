"""The PDF libraries are used by one thread at a time (#911).

A second thread in PDFium or MuPDF ends the process, but only sometimes. So the
tests use stand-ins that fail each time two threads are inside at once.
"""

from __future__ import annotations

import ast
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf
import pytest

import openkb
from openkb import context_length, converter, indexer
from openkb.library_lock import pdfium_until_first_request, uses_pymupdf

THREADS = 4


class _OneThreadOnly:
    """Stands for a library: notes when a second thread comes in."""

    def __init__(self) -> None:
        self._busy = threading.Lock()
        self.visits = 0
        self.overlaps = 0

    def __enter__(self) -> None:
        self.visits += 1
        if not self._busy.acquire(blocking=False):
            self.overlaps += 1
            raise AssertionError("two threads in the library at once")
        time.sleep(0.01)  # lets the other threads run into it

    def __exit__(self, *_error) -> None:
        self._busy.release()


def _together(function) -> list:
    """Call ``function(n)`` in several threads that start at the same moment."""
    start = threading.Barrier(THREADS)

    def run(number: int):
        start.wait(timeout=20)
        return function(number)

    with ThreadPoolExecutor(THREADS) as pool:
        return list(pool.map(run, range(THREADS)))


CALLS = {
    "page count": lambda pdf, out: converter.get_pdf_page_count(pdf),
    "has text": lambda pdf, out: converter._pdf_has_text(pdf),
    "text with pictures": lambda pdf, out: converter._pdf_to_markdown(pdf, "d", out),
    "pages": lambda pdf, out: indexer._convert_pdf_to_pages(pdf, "d", out),
    "table of contents": lambda pdf, out: indexer._local_modes(pdf),
    "size": lambda pdf, out: context_length.refuse_long_pdf("d", pdf, 100_000, "gpt-4o"),
}


@pytest.mark.parametrize("call", [*CALLS.values(), None], ids=[*CALLS, "all at once"])
def test_pymupdf_is_used_by_one_thread_at_a_time(tmp_path, monkeypatch, call):
    pdf = tmp_path / "a.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Some text")
        doc.save(pdf)
    library = _OneThreadOnly()
    real_open = pymupdf.open

    class Watched:
        def __init__(self, path) -> None:
            self._path = path

        def __enter__(self):
            library.__enter__()
            self._doc = real_open(self._path)
            return self._doc

        def __exit__(self, *error) -> None:
            self._doc.close()
            library.__exit__(*error)

    monkeypatch.setattr(pymupdf, "open", Watched)
    calls = [call] if call else list(CALLS.values())

    _together(lambda n: [c(pdf, tmp_path / str(n)) for c in calls])

    assert library.visits == THREADS * len(calls)
    assert library.overlaps == 0


def test_every_use_of_pymupdf_is_guarded():
    """Each function that reads a PDF is decorated; images.py leaves it to its callers."""
    reads_a_pdf = re.compile(r"pymupdf\.open\(|(?<!\w)convert_pdf_(?:to_pages|with_images)\(")
    found = []
    for path in Path(openkb.__file__).parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "import pypdfium2" not in text, path
        if path.name == "images.py":
            continue
        for node in ast.parse(text).body:
            if not reads_a_pdf.search(ast.get_source_segment(text, node) or ""):
                continue
            assert isinstance(node, ast.FunctionDef), path
            assert any("uses_pymupdf" in ast.unparse(d) for d in node.decorator_list), node.name
            found.append(node.name)
    assert len(found) == 6, found


def test_a_guarded_function_may_call_another_one():
    @uses_pymupdf
    def inner() -> int:
        return 1

    @uses_pymupdf
    def outer() -> int:
        return inner() + 1

    assert outer() == 2


def test_pdfium_is_free_again_from_the_first_request_on():
    library = _OneThreadOnly()
    asking = threading.Barrier(THREADS)

    def index(_number: int) -> None:
        with pdfium_until_first_request() as on_request:
            with library:
                pass
            on_request({"model": "m"})
            on_request({"model": "m"})
            asking.wait(timeout=20)  # passes only if all of them ask the model at once

    _together(index)

    assert (library.visits, library.overlaps) == (THREADS, 0)


def test_another_thread_may_make_the_first_request():
    with pdfium_until_first_request() as on_request:
        thread = threading.Thread(target=on_request, args=({},))
        thread.start()
        thread.join()
        with pdfium_until_first_request():
            pass


@pytest.mark.parametrize("error", [None, ValueError])
def test_pdfium_is_free_again_without_a_request(error):
    try:
        with pdfium_until_first_request():
            if error:
                raise error
    except ValueError:
        pass
    assert _together(lambda n: _enter_pdfium()) == [True] * THREADS


def _enter_pdfium() -> bool:
    with pdfium_until_first_request():
        return True
