"""The configuration reference must match the shipped example (#180).

``examples/configuration/README.md`` says it quotes ``config.yaml.example``
verbatim; it had already lost two blocks, one of them the destructive
``auto_delete_added_files``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLE = (_REPO_ROOT / "config.yaml.example").read_text(encoding="utf-8")
_REFERENCE = (_REPO_ROOT / "examples" / "configuration" / "README.md").read_text(encoding="utf-8")


def test_reference_quotes_the_example_verbatim():
    section = _REFERENCE.split("## 2. `.openkb/config.yaml` reference", 1)[1]
    quoted = re.search(r"```yaml\n(.*?)```", section, re.DOTALL)
    assert quoted, "the reference no longer quotes the example"
    assert quoted.group(1).rstrip() == _EXAMPLE.rstrip()


@pytest.mark.parametrize("key", ["auto_delete_added_files", "generation"])
def test_key_is_documented(key):
    assert f"# {key}:" in _EXAMPLE
    assert f"| `{key}` |" in _REFERENCE
