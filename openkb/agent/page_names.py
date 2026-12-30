"""Keep two concepts, or two entities, of one plan out of one page file (#612)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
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


def _read(page: Path) -> str | None:
    try:
        return page.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):  # also a name that is too long for a file
        return None


def _is_about(page: str, name: str) -> bool:
    """Whether the first heading of the page, or its text if it has none, has the name."""
    heading = re.search(r"^#{1,6}[ \t]+(.+)$", page, re.M)
    text = unicodedata.normalize("NFKC", heading[1] if heading else page).casefold()
    wanted = re.escape(unicodedata.normalize("NFKC", name).strip().casefold())
    ends = [match.end() for match in re.finditer(rf"(?<!\w){wanted}(?![\w+#])", text)]
    # ``\w`` has no vowel signs: "योगी" is another word than "योग".
    return any(not unicodedata.category(text[end : end + 1] or " ").startswith("M") for end in ends)


def keep_pages_without_marks(
    pages_dir: Path,
    items: list[dict],
    related: list[str],
    new_name: Callable[[str], str],
    old_name: Callable[[str], str],
) -> None:
    """Point the names of a plan at the pages that exist under their file names before #642.

    Those names had no vowel signs. Without this a second page would be made for the
    same concept. A page under the new name comes first. Several names can have one old
    file name: the page stays with the name in its heading, or else with the first one,
    and the others get pages of their own. Names that also share the new file name must
    find the same pages again with the next document.
    """

    def exists(stem: str) -> bool:
        try:
            return (pages_dir / f"{stem}.md").exists()
        except OSError:  # the name is too long for a file
            return False

    all_names = [*(item["name"] for item in items), *related]
    names = list({fold(name): name for name in reversed(all_names)}.values())[::-1]
    taken = {new_name(name) for name in names}

    def about(stem: str, group: list[str]) -> list[str]:
        page = _read(pages_dir / f"{stem}.md") or ""
        return [name for name in group if _is_about(page, name)]

    def has_new_page(name: str) -> bool:
        new = new_name(name)
        if not exists(new):
            return False
        rivals = [other for other in names if new_name(other) == new]
        if len(rivals) > 1:
            return about(new, rivals) == [name] or exists(with_digest(new, fold(name)))
        return bool(about(new, [name])) or not about(old_name(name), [name])

    found: dict[str, str] = {}  # by ``fold``: other spaces or hyphens are the same concept
    shared: dict[str, list[str]] = {}
    for name in names:
        old, new = old_name(name), new_name(name)
        if old == new or has_new_page(name):
            continue
        own = with_digest(old, fold(name))  # the second page of a shared name
        if own not in taken and exists(own):
            found[fold(name)] = own
        elif old not in taken and exists(old):
            shared.setdefault(old, []).append(name)
    for old, candidates in shared.items():
        found[fold((about(old, candidates) or candidates)[0])] = old

    for item in items:
        if old_page := found.get(fold(item["name"])):
            item.setdefault("title", item["name"])
            item["name"] = old_page
    related[:] = [found.get(fold(name), name) for name in related]


def keep_old_pages(
    pages_dir: Path, items: list[dict], related: list[str], file_name: Callable[[str], str]
) -> None:
    """Point the names of a plan at pages that were written under their old file names.

    Before #612 "C++" was written to ``C.md``. Without this a second page,
    ``Cpp.md``, would be made for it. ``C.md`` may also be about C or C#, so its
    heading must have the name. A page under the new name comes first, and a
    file name that another item of the plan has stays with that item.
    """
    taken = {file_name(name) for name in [*(item["name"] for item in items), *related]}

    def old_page(name: str) -> str | None:
        old = re.sub(r"[^\w\-]", "-", unicodedata.normalize("NFKC", name)).strip("-")
        if not old or old in taken or _read(pages_dir / f"{file_name(name)}.md") is not None:
            return None
        page = _read(pages_dir / f"{old}.md")
        if page is None or not _is_about(page, name):
            return None
        taken.add(old)
        return old

    for item in items:
        if old := old_page(item["name"]):
            item.setdefault("title", item["name"])
            item["name"] = old
    related[:] = [old_page(name) or name for name in related]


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
