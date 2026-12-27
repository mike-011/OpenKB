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
from openkb import context_length, converter, indexer, library_lock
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


# Reads a PDF with PyMuPDF; "fitz" is its old name.
READS_A_PDF = re.compile(
    r"\b(?:pymupdf|fitz)\.(?:open|Document)\b|(?<!\w)convert_pdf_(?:to_pages|with_images)\("
)
# Imports that hide a use from the pattern above, and PDFium, which only PageIndex uses.
HIDDEN_IMPORT = re.compile(
    r"\bfrom\s+(?:pymupdf|fitz)\b|\bimport\s+(?:pymupdf|fitz)\s+as\b"
    r"|\b(?:from|import)\s+pypdfium2\b"
)


@pytest.mark.parametrize(
    ("pattern", "code"),
    [
        (READS_A_PDF, "pymupdf.open(path)"),
        (READS_A_PDF, "pymupdf.Document(path)"),
        (READS_A_PDF, "images.convert_pdf_to_pages(path)"),
        (HIDDEN_IMPORT, "from pymupdf import open"),
        (HIDDEN_IMPORT, "import pymupdf as mu"),
        (HIDDEN_IMPORT, "import pypdfium2 as pdfium"),
        (HIDDEN_IMPORT, "from pypdfium2 import PdfDocument"),
    ],
)
def test_the_search_for_unguarded_code_knows_each_way_to_use_a_library(pattern, code):
    assert pattern.search(code)


def test_every_use_of_pymupdf_is_guarded():
    """Each function that reads a PDF is decorated; images.py leaves it to its callers."""
    found = []
    for path in Path(openkb.__file__).parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not HIDDEN_IMPORT.search(text), path
        if path.name == "images.py":
            continue
        for node in ast.parse(text).body:
            if not READS_A_PDF.search(ast.get_source_segment(text, node) or ""):
                continue
            assert isinstance(node, ast.FunctionDef), path
            assert any("uses_pymupdf" in ast.unparse(d) for d in node.decorator_list), node.name
            found.append(node.name)
    assert len(found) == 6, found


def test_after_an_error_the_page_is_freed_under_the_lock():
    freed_under_the_lock = []

    class Page:
        def __del__(self) -> None:
            freed_under_the_lock.append(library_lock._pymupdf._is_owned())

    def read(page: Page) -> None:
        try:
            raise ValueError("damaged font")
        except ValueError:
            raise RuntimeError("damaged page") from None

    @uses_pymupdf
    def pages() -> None:
        read(Page())

    with pytest.raises(RuntimeError, match="damaged page") as error:
        pages()

    assert freed_under_the_lock == [True]
    assert error.traceback[-1].name == "read"  # the log still shows where it failed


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
            on_request()
            on_request()
            asking.wait(timeout=20)  # passes only if all of them ask the model at once

    _together(index)

    assert (library.visits, library.overlaps) == (THREADS, 0)


def test_another_thread_may_make_the_first_request():
    with pdfium_until_first_request() as on_request:
        thread = threading.Thread(target=on_request)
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
