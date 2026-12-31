"""Guard shipped module text against personal identifiers (rule #77).

A data-hygiene review (issue #234) found personal identifiers in shipped
docstrings: a reference to a specific personal machine and a person's
first name tagged as an editorial aside. Golden-principles rule #77 keeps
personal and infrastructure identifiers out of this public repo, and such
prose stays reachable in git history even after it is deleted.

The detectors below are deliberately generic and carry no literal
identifier values: writing the scrubbed values into a test would put them
straight back into public history (CONTRIBUTING: "the value goes into
neither the body nor a comment - write the category and the place").
Failure messages therefore name only the category and the file:line.

Scope: the full text of the shipped Python modules under ``openkb/``,
``scripts/`` and ``AGENTS/`` - docstrings, comments and strings alike, because identifiers
have leaked through test comments before. The same rule applies to the
whole repo; this gate lints the shipped surface where prose lives.

Failure messages carry remediation in the shape of
tests/test_example_configs.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import openkb

_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_SCAN_ROOTS = (_PKG, _REPO_ROOT / "scripts", _REPO_ROOT / "AGENTS")

# How the personal name slipped in: a parenthetical editorial aside tagged
# with a bare capitalized name. Matches the shape, never a name.
_NAME_TAGGED_ASIDE = re.compile(r"\([A-Z][a-z]+: ")

# Category vocabulary, not values: consumer and SMB hardware brands, which
# appear in prose only when someone describes their own machine.
_HARDWARE_BRAND = re.compile(
    r"\b(acer|asrock|asus|dell|fujitsu|gigabyte|imac|lenovo|macbook|"
    r"msi|poweredge|proliant|qnap|supermicro|synology|thinkcentre|"
    r"thinkstation)\b",
    re.IGNORECASE,
)


def _shipped_modules() -> list[Path]:
    """Every shipped .py file under the scanned roots."""
    files: list[Path] = []
    for root in _SCAN_ROOTS:
        files.extend(sorted(root.rglob("*.py")))
    return files


def _violations(pattern: re.Pattern[str], category: str) -> list[str]:
    """One 'file:line: category. How to fix: ...' entry per offending line.

    Only the category and the place are reported - never the offending
    text itself, so this output is safe to paste anywhere.
    """
    problems: list[str] = []
    for path in _shipped_modules():
        rel = path.relative_to(_REPO_ROOT).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                problems.append(
                    f"{rel}:{lineno}: {category} in shipped module text. "
                    "How to fix: rewrite the prose without the identifier - "
                    "rule #77 keeps personal and infrastructure identifiers "
                    "out of this public repo."
                )
    return problems


def test_no_name_tagged_asides_in_shipped_modules():
    problems = _violations(_NAME_TAGGED_ASIDE, "personal-name identifier")
    assert not problems, "\n".join(problems)


def test_no_hardware_brand_references_in_shipped_modules():
    problems = _violations(_HARDWARE_BRAND, "personal-machine identifier")
    assert not problems, "\n".join(problems)
