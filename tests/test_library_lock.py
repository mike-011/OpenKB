"""The PDF libraries are used by one thread at a time (#911).

A second thread in PDFium or MuPDF ends the process, but only sometimes. So the
tests use stand-ins that fail each time two threads are inside at once.
"""

from __future__ import annotations

import ast
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

import litellm
import pymupdf
import pytest
from litellm.integrations.custom_logger import CustomLogger

import openkb
from openkb import context_length, converter, indexer, library_lock, logger_notice
from openkb.library_lock import pdfium_until_first_request, uses_pymupdf

THREADS = 4


class _OneThreadOnly:
    """Stands for a library: notes when a second thread comes in.

    A visitor stays until every other thread that still has a visit to make waits
    for the lock, or has come in past it. So a missing lock is always noticed.
    """

    def __init__(self, monkeypatch, lock: str, visits_per_thread: int = 1) -> None:
        self._changed = threading.Condition()
        self._visits_per_thread = visits_per_thread
        self._visits_of: Counter[int] = Counter()
        self._busy = False
        self._kept_out = 0
        self.overlaps = 0
        self.alone = 0  # visits that no other thread came to disturb
        monkeypatch.setattr(library_lock, lock, _Door(self, getattr(library_lock, lock)))

    def _all_here(self) -> bool:
        me = threading.get_ident()
        done = sum(
            count == self._visits_per_thread
            for thread, count in self._visits_of.items()
            if thread != me
        )
        return bool(self.overlaps or self.alone) or self._kept_out == THREADS - 1 - done

    def kept_out(self, change: int) -> None:
        with self._changed:
            self._kept_out += change
            self._changed.notify_all()

    def __enter__(self) -> None:
        with self._changed:
            self._visits_of[threading.get_ident()] += 1
            if self._busy:
                self.overlaps += 1
                self._changed.notify_all()
                raise AssertionError("two threads in the library at once")
            self._busy = True
            if not self._changed.wait_for(self._all_here, timeout=20):
                self.alone += 1

    def __exit__(self, *_error) -> None:
        with self._changed:
            self._busy = False

    def check(self) -> None:
        assert self.overlaps == 0, "two threads in the library at once"
        assert self.alone == 0, "the other threads did not come to the lock"
        assert self._visits_of.total() == THREADS * self._visits_per_thread


class _Door:
    """The real lock of a library; tells the stand-in who has to wait for it."""

    def __init__(self, library: _OneThreadOnly, lock) -> None:
        self._library = library
        self._lock = lock
        self.release = lock.release

    def acquire(self) -> None:
        if self._lock.acquire(blocking=False):
            return
        self._library.kept_out(+1)
        self._lock.acquire()
        self._library.kept_out(-1)

    __enter__ = acquire

    def __exit__(self, *_error) -> None:
        self.release()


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
    calls = [call] if call else list(CALLS.values())
    library = _OneThreadOnly(monkeypatch, "_pymupdf", len(calls))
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

    _together(lambda n: [c(pdf, tmp_path / str(n)) for c in calls])

    library.check()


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


def test_pdfium_is_free_again_from_the_first_request_on(monkeypatch):
    library = _OneThreadOnly(monkeypatch, "_pdfium")
    asking = threading.Barrier(THREADS)

    def index(_number: int) -> None:
        with pdfium_until_first_request() as on_request:
            with suppress(AssertionError), library:  # library.check() reports it
                pass
            on_request()
            on_request()
            asking.wait(timeout=20)  # passes only if all of them ask the model at once

    _together(index)

    library.check()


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


@pytest.mark.parametrize("own", [["x"], {"x"}, {"x": None}, None])
def test_the_loggers_of_the_user_can_have_any_form(monkeypatch, own):
    """``litellm: {callbacks: {langfuse: }}`` stopped the add of each long PDF."""
    monkeypatch.setattr(litellm, "callbacks", own)
    for _ in range(2):
        with indexer._pdfium_for("flash"):
            pass
        context_length.watch_requests(1000)
    context_length.watch_requests(None)
    loggers = [indexer._request_starts, context_length._size_logger]
    assert litellm.callbacks == [*(own or []), *loggers]


@pytest.mark.parametrize("first", ["add", "forget"])
def test_two_threads_lose_no_logger(monkeypatch, first):
    """Each wrote a list without the logger of the other (#1105)."""
    reading, go_on = threading.Event(), threading.Event()

    class Slow(list):
        def __iter__(self):
            if not reading.is_set():
                reading.set()
                go_on.wait(5)
            return super().__iter__()

    monkeypatch.setattr(logger_notice, "_loggers_before", {n: [] for n in logger_notice._ALL_LISTS})
    monkeypatch.setattr(logger_notice, "_configured", "other")
    monkeypatch.setattr(litellm, "callbacks", Slow(["x"]))
    mine = CustomLogger()
    added = [mine]
    if first == "add":
        other = CustomLogger()
        added.append(other)
        one = threading.Thread(target=context_length.add_own_logger, args=(other,))
    else:
        one = threading.Thread(target=logger_notice.forget_loggers, args=({},))
    one.start()
    assert reading.wait(5)
    two = threading.Thread(target=context_length.add_own_logger, args=(mine,))
    two.start()
    two.join(0.5)  # without the lock it is done now
    go_on.set()
    one.join(5)
    two.join(5)
    assert all(logger in litellm.callbacks for logger in added)
