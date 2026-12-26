"""Shell and batch scripts as Markdown: what the comments say, then the code.

Scripts are only read, never run.
"""

from __future__ import annotations

import codecs
import re
from pathlib import Path

# Extension -> language of the Markdown code block.
SCRIPT_LANGUAGES = {".sh": "bash", ".bat": "bat", ".cmd": "bat"}

# Encodings Russian and Ukrainian scripts are found in when they are not UTF-8.
# koi8_u and cp1125 are the Ukrainian variants of koi8_r and cp866 and differ
# from them in a few letters only.
_CYRILLIC = ("cp1251", "cp866", "koi8_u", "cp1125", "koi8_r")
# Letters of Russian and Ukrainian text, the most frequent first.
_LETTERS = "оаеинтрсвлкмдпуяьзбгчйіхжшюцїєщфґыэъё"
_WEIGHT = {letter: len(_LETTERS) - i for i, letter in enumerate(_LETTERS)}
_RUN = re.compile(r"(.)\1{2,}")
_WORD = re.compile(r"\w+")
_BATCH_COMMENT = re.compile(r"\s*@?(?:rem(?=\s|$)|::)(.*)", re.IGNORECASE)
_SHELL_COMMENT = re.compile(r"\s*#+(?!!)(.*)")


def _score(text: str) -> float:
    """How much *text* looks like Russian or Ukrainian; higher is better."""
    score = 0.0
    # Runs such as a ruler drawn with one character say nothing about language.
    for word in _WORD.findall(_RUN.sub(" ", text)):
        foreign = [c for c in word if ord(c) > 127]
        if not foreign:
            continue
        score += sum(_WEIGHT.get(c.lower(), -20) for c in foreign)
        # "пРИВЕТ" is the usual sign of KOI8 read as cp1251 or the reverse.
        if len(word) > 1 and word != word.lower() and word not in (word.upper(), word.capitalize()):
            score -= 20 * len(foreign)
        # A Cyrillic letter inside a Latin word: Western text. The Latin "i" is
        # common in Ukrainian text typed without a Ukrainian layout.
        if re.search(r"[a-hj-z]", word, re.IGNORECASE):
            score -= 40 * len(foreign)
    return score - 20 * text.count("\ufffd")


def decode_script(data: bytes) -> str:
    """Decode *data*, telling the Cyrillic encodings apart by letter frequency."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    candidates = [data.decode(name, errors="replace") for name in _CYRILLIC]
    best = max(candidates, key=_score)
    return best if _score(best) > 0 else data.decode("cp1252", errors="replace")


def _looks_greek(data: bytes) -> bool:
    """Greek marks one vowel in most words; Cyrillic read as Greek does not."""
    text = data.decode("cp1253", errors="replace")
    words = re.findall(r"[\u0370-\u03ff]{3,}", text)
    marked = sum(1 for word in words if re.search("[άέήίόύώ]", word))
    return marked * 2 > len(words)


def decode_if_cyrillic(data: bytes) -> str | None:
    """Decode *data* if it is clearly Russian or Ukrainian in an old encoding.

    ``None`` means "leave it to the usual path": UTF-8, too little Cyrillic to
    be sure, or another language. The limits were measured on texts in 24
    languages; Greek was the only one that needed a check of its own.
    """
    try:
        data.decode("utf-8")
        return None
    except UnicodeDecodeError:
        pass
    text = max((data.decode(name, errors="replace") for name in _CYRILLIC), key=_score)
    foreign = sum(ord(c) > 127 for c in text)
    letters = {c for c in text.lower() if c in _WEIGHT}
    if len(letters) < 10 or _score(text) < 20 * foreign or _looks_greek(data):
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def comment_blocks(code: str, suffix: str) -> list[tuple[int, str]]:
    """Return ``(line number, text)`` for every block of whole-line comments."""
    pattern = _SHELL_COMMENT if suffix == ".sh" else _BATCH_COMMENT
    blocks: list[tuple[int, str]] = []
    open_block = False
    for number, line in enumerate(code.split("\n"), start=1):
        match = pattern.fullmatch(line)
        text = match[1].strip() if match else ""
        if not any(c.isalnum() for c in text):
            open_block = False  # code, an empty comment or a ruler
        elif open_block:
            blocks[-1] = (blocks[-1][0], f"{blocks[-1][1]} {text}")
        else:
            blocks.append((number, text))
            open_block = True
    return blocks


def script_to_markdown(path: Path) -> str:
    """Render the script at *path* as a Markdown page."""
    suffix = path.suffix.lower()
    code = decode_script(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n")
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    parts = [f"# {path.name}"]
    blocks = comment_blocks(code, suffix)
    if blocks:
        parts.append("## Comments in the script")
        parts.append("\n".join(f"- Line {number}: {text}" for number, text in blocks))
    parts.append("## Code")
    parts.append(f"{fence}{SCRIPT_LANGUAGES[suffix]}\n{code.rstrip()}\n{fence}")
    return "\n\n".join(parts) + "\n"
