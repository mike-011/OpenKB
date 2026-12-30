"""One thread at a time in each library that reads PDFs (#911).

PDFium (used by PageIndex) and MuPDF (PyMuPDF) must not run in two threads at
once: the process can end with a segmentation fault. The server adds documents to
several knowledge bases at the same time, each in its own thread.

These locks are the innermost ones. The lock of a knowledge base comes first,
and code that holds a lock of this module takes no other lock and calls no model.
"""

from __future__ import annotations

import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

_pymupdf = threading.RLock()
_pdfium = threading.Lock()  # no RLock: another thread may release it


def _free_locals(error: BaseException | None) -> None:
    """Drop what the failed functions hold: a page must be freed under the lock, too.

    The error keeps their variables alive until somebody has handled it.
    """
    while error is not None:
        traceback.clear_frames(error.__traceback__)
        error = error.__context__


def uses_pymupdf(function: Callable[P, T]) -> Callable[P, T]:
    """Decorate every function that calls PyMuPDF. Its result must hold no PyMuPDF object."""

    @wraps(function)
    def alone(*args: P.args, **kwargs: P.kwargs) -> T:
        with _pymupdf:
            try:
                return function(*args, **kwargs)
            except BaseException as error:
                _free_locals(error)
                raise

    return alone


@contextmanager
def pdfium_until_first_request() -> Iterator[Callable[[], None]]:
    """Hold PDFium in the block, or until the function it gives is called.

    ``submit_document`` of PageIndex first reads the whole PDF and then asks the
    model, for minutes. The indexer calls the given function just before each
    request, so other documents are read while the model works.
    """
    _pdfium.acquire()
    held = [True]

    def release() -> None:
        try:
            held.pop()  # atomic: several requests may start at once
        except IndexError:
            return
        _pdfium.release()

    try:
        yield release
    finally:
        release()
