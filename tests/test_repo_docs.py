"""Mechanical guards for the repository's map documents (README.md, AGENTS.md).

Raised by review #162 (mike-011/OpenKB#163):
- README.md in-page links broke on emoji headings (``# ⚙️ Usage``): emoji
  slugs are renderer-dependent, so section links must be pinned to explicit
  ``<a id="...">`` anchors (the pattern already used by ``skill-factory``).

The companion AGENTS.md module-map guard (every module under ``openkb/`` named
in the map section) ships together with the map change itself, which is
pending maintainer approval — AGENTS.md is a protected file and the write was
declined. The exact pending diff and test are preserved in the PR body.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_README = _REPO_ROOT / "README.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_readme_inpage_links_have_explicit_anchors() -> None:
    """Every ``(#...)`` link in README.md targets an explicit ``<a id>`` anchor.

    Emoji headings (``# ⚙️ Usage``) slug differently across renderers, so
    in-page links resolve only against explicit anchors.
    """
    text = _read(_README)
    ids = set(re.findall(r'<a id="([^"]+)"', text))
    targets = re.findall(r"\]\(#([^)]+)\)", text)
    broken = sorted({t for t in targets if t not in ids})
    assert not broken, f"README.md in-page links without an explicit <a id> anchor: {broken}"
