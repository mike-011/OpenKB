"""Keep two concepts, or two entities, of one plan out of one page file (#612)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable
from typing import Any

from openkb.safe_names import JOINERS

# A file name may have 255 bytes on the usual file systems. The page adds ".md",
# and an atomic write adds "." in front and "." + 8 characters + ".tmp" behind.
# All names up to this length could be written before the limit was added, so
# they stay as they are.
MAX_NAME_BYTES = 255 - len(".md") - len("..12345678.tmp")
_DIGEST_LEN = 8


def with_digest(slug: str, text: str) -> str:
    """Return ``slug`` with a short digest of ``text``, never over the limit.

    The slug is cut, not the digest: a number or a digest that goes over the
    limit would be cut off again and two names would share a file. The digest
    depends only on ``text``, so a later document finds the same page.
    """
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:_DIGEST_LEN]
    cut = slug.encode("utf-8")[: MAX_NAME_BYTES - _DIGEST_LEN - 1].decode("utf-8", "ignore")
    # Do not cut between a letter and the marks on it.
    while cut and unicodedata.category(slug[len(cut) : len(cut) + 1] or "-").startswith("M"):
        cut = cut[:-1]
    return f"{cut.rstrip('-' + JOINERS)}-{digest}"


def fold(name: str) -> str:
    """The name without the differences that do not make another concept."""
    return re.sub(r"[\s_-]+", " ", unicodedata.normalize("NFKC", name)).strip().casefold()


def refuse_shared_files(results: list[Any], file_name: Callable[[str], str]) -> list[Any]:
    """Turn a page that would go over another page of this run into a failure.

    ``results`` holds exceptions and tuples that start with the item's name. The
    plan already has distinct file names; this is the last check before the
    pages are written. A failure is counted, so the compile is not complete.
    """
    seen: set[str] = set()
    checked: list[Any] = []
    for result in results:
        if not isinstance(result, BaseException):
            slug = file_name(result[0])
            if slug in seen:
                result = ValueError(f"{result[0]!r} would overwrite another page: {slug}.md")
            seen.add(slug)
        checked.append(result)
    return checked
