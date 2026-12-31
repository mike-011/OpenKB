"""Which characters stay in the name of a wiki page.

One rule for document names, concept and entity names and the names of saved
chats (#631, #642, #643). ``\\w`` alone does not match combining marks, so the
vowel signs of Hindi, Tamil, Thai and similar scripts were lost.
"""

from __future__ import annotations

import re
import unicodedata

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
