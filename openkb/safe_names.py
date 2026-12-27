"""Which characters stay in the name of a wiki page.

One rule for document names, concept and entity names and the names of saved
chats (#631, #642, #643). ``\\w`` alone does not match combining marks, so the
vowel signs of Hindi, Tamil, Thai and similar scripts were lost.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

JOINERS = "\u200c\u200d"  # zero-width non-joiner and joiner

_WORD_CHAR_RE = re.compile(r"\w")
# Marks that are not the vowel signs of one script: stress and accents, symbol
# marks, variation selectors.
_GENERAL_MARK_RE = re.compile(
    "[\u0300-\u036f\u0483-\u0489\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff"
    "\ufe00-\ufe2f\U000e0100-\U000e01ef]"
)
# Scripts that write a joiner inside a word: Arabic and Syriac, the scripts of
# India and Sri Lanka, Myanmar, Khmer.
_JOINER_SCRIPT_RE = re.compile("[\u0600-\u08ff\u0900-\u0dff\u1000-\u109f\u1780-\u17ff]")
# The rule for concept and entity names before #642.
_OLD_UNSAFE_RE = re.compile(r"[^\w\-]")


def blank_unsafe(text: str, *, european_as_before: bool = False) -> str:
    """Return ``text`` with a space for each character that does not belong in a name.

    Letters, digits, ``_`` and ``-`` stay. A combining mark stays after a kept
    letter or digit: the variation selector of an emoji goes with the emoji. A
    zero-width joiner or non-joiner stays between two letters, where Persian and
    Sinhala need it, and is removed anywhere else.

    With ``european_as_before`` general marks and joiners after a letter of
    other scripts are treated as any other unsafe character. So no English,
    Russian or Ukrainian name differs from the one that was made before.
    """
    chars: list[str] = []
    in_word = False
    for index, char in enumerate(text):
        if char in JOINERS:
            if european_as_before and not (index and _JOINER_SCRIPT_RE.match(text, index - 1)):
                chars.append(" ")
                in_word = False
            elif in_word and _WORD_CHAR_RE.match(text, index + 1):
                chars.append(char)
            continue
        is_mark = unicodedata.category(char) in ("Mn", "Mc") and not (
            european_as_before and _GENERAL_MARK_RE.match(char)
        )
        in_word = bool(_WORD_CHAR_RE.match(char)) or (in_word and is_mark)
        chars.append(char if in_word or char == "-" else " ")
    return "".join(chars)


def _old_page_name(name: str) -> str | None:
    """The file name that ``name`` had before #642, ``None`` if it is the same."""
    name = unicodedata.normalize("NFKC", name)
    old = _OLD_UNSAFE_RE.sub("-", name)
    new = blank_unsafe(name, european_as_before=True).replace(" ", "-")
    return old.strip("-") if old != new else None


def keep_old_page_names(pages_dir: Path, items: list[dict], related: list[str]) -> None:
    """Point the names of a plan at the pages that exist under their old file names.

    A knowledge base made before #642 has pages without the vowel signs. Without
    this a second page would be made for the same concept. A page under the new
    name comes first.
    """

    def exists(stem: str) -> bool:
        try:
            return (pages_dir / f"{stem}.md").exists()
        except OSError:  # the name is too long for a file
            return False

    def old_page(name: str, new: str) -> str | None:
        old = _old_page_name(name)
        return old if old and not exists(new) and exists(old) else None

    def new_name(name: str) -> str:
        cleaned = blank_unsafe(unicodedata.normalize("NFKC", name), european_as_before=True)
        return cleaned.replace(" ", "-").strip("-")

    for item in items:
        if old := old_page(item["name"], new_name(item["name"])):
            item.setdefault("title", item["name"])
            item["name"] = old
    related[:] = [old_page(name, new_name(name)) or name for name in related]
