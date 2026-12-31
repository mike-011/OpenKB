"""No file has a character that hides text or changes its order on the screen (#1173).

With them a reviewer sees other code than the computer runs, or an agent reads an order
that no person sees. Where a test or a program needs one, write its escape, such as \\u200b.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import openkb

_ROOT = Path(openkb.__file__).resolve().parents[1]
_HIDDEN = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
    "\u2800\u3164\ufe00-\ufe0e\ufeff\uffa0\U000e0000-\U000e01ef]"
)


def _hidden(data: bytes) -> list[str]:
    if b"\0" in data:
        return []  # a picture or another binary file
    return sorted({ascii(char) for char in _HIDDEN.findall(data.decode("utf-8", "replace"))})


def test_no_file_has_a_hidden_character():
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=_ROOT, capture_output=True, check=True)
    paths = [_ROOT / name for name in listed.stdout.decode().split("\0") if name]
    assert len(paths) > 100, "the check would be empty"
    found = {
        ascii(str(path.relative_to(_ROOT))): chars
        for path in paths
        if path.is_file() and (chars := _hidden(path.read_bytes()) + _hidden(path.name.encode()))
    }
    assert not found, f"write the escape instead of the character: {found}"


def test_the_check_notices():
    assert _hidden("a\u202eb\u200b \U000e0041".encode()) == [
        "'\\U000e0041'",
        "'\\u200b'",
        "'\\u202e'",
    ]
    assert _hidden("Привіт, “світ” – 你好 👩".encode()) == []
