"""Gate: the AGENTS.md module map names every Python module under openkb/.

Failure messages carry remediation (rule + why + how to fix) so the guidance
lands directly in agent context. AGENTS.md is the map agents navigate the code
by — a module missing from it is invisible to them (issue #171).
"""

from __future__ import annotations

import re
from pathlib import Path

import openkb

# Resolve the repo from the imported module (not path math relative to this
# file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_AGENTS_MD = _REPO_ROOT / "AGENTS.md"


def _module_paths(pkg: Path) -> list[str]:
    return sorted(
        p.relative_to(pkg).as_posix() for p in pkg.rglob("*.py") if "__pycache__" not in p.parts
    )


def _map_section(text: str) -> str:
    match = re.search(r"^## Module map.*?(?=^## )", text, re.S | re.M)
    assert match, (
        "AGENTS.md no longer has a '## Module map' section — restore it; "
        "it is the code map agents rely on."
    )
    return match.group(0)


def _missing_from_map(modules: list[str], section: str) -> list[str]:
    missing = []
    for rel in modules:
        # Match the module path as a standalone token: the lookbehind keeps a
        # bare basename from counting when it only appears inside a qualified
        # path (`state.py` must not pass via ``connectors/state.py``).
        if not re.search(rf"(?<![\w/.]){re.escape(rel)}", section):
            missing.append(rel)
    return missing


def test_matcher_distinguishes_qualified_names():
    # Detector self-check: a basename inside a qualified path is not coverage
    # for the bare module, and the qualified path is coverage for itself.
    section = "- `connectors/state.py` — derived sync status."
    assert _missing_from_map(["state.py"], section) == ["state.py"]
    assert _missing_from_map(["connectors/state.py"], section) == []


def test_scan_is_not_vacuous():
    modules = _module_paths(_PKG)
    assert len(modules) > 10, (
        f"only {len(modules)} modules found under {_PKG} — the scan would "
        "be vacuous; package layout changed, update this gate."
    )
    assert "cli.py" in modules


def test_module_map_names_every_module():
    section = _map_section(_AGENTS_MD.read_text(encoding="utf-8"))
    missing = _missing_from_map(_module_paths(_PKG), section)
    if missing:
        lines = "\n".join(f"  - openkb/{rel}" for rel in missing)
        raise AssertionError(
            f"The AGENTS.md module map omits {len(missing)} module(s):\n"
            f"{lines}\n\n"
            "How to fix: name every module in the '## Module map' section of "
            "AGENTS.md, one line per module group. AGENTS.md must stay a short "
            "map, so group related modules on one line rather than expanding "
            "prose (issue #171)."
        )
