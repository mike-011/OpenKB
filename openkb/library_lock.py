"""One thread at a time in each library that reads PDFs (#911).

PDFium (used by PageIndex) and MuPDF (PyMuPDF) must not run in two threads at
once: the process can end with a segmentation fault. The server adds documents to
several knowledge bases at the same time, each in its own thread.

These locks are the innermost ones. The lock of a knowledge base comes first,
and code that holds a lock of this module takes no other lock and calls no model.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

_pymupdf = threading.RLock()
_pdfium = threading.Lock()  # no RLock: another thread may release it


def uses_pymupdf(function: Callable[P, T]) -> Callable[P, T]:
    """Decorate every function that calls PyMuPDF. Its result must hold no PyMuPDF object."""

    @wraps(function)
    def alone(*args: P.args, **kwargs: P.kwargs) -> T:
        with _pymupdf:
            return function(*args, **kwargs)

    return alone


@contextmanager
def pdfium_until_first_request() -> Iterator[Callable[[Any], None]]:
    """Hold PDFium in the block, or until the function it gives is called.

    ``submit_document`` of PageIndex first reads the whole PDF and then asks the
    model, for minutes. LiteLLM calls the given function (as ``logger_fn``) just
    before each request, so other documents are read while the model works.
    """
    _pdfium.acquire()
    held = [True]

    def release(_request: Any = None) -> None:
        try:
            held.pop()  # atomic: several requests may start at once
        except IndexError:
            return
        _pdfium.release()

    try:
        yield release
    finally:
        release()
