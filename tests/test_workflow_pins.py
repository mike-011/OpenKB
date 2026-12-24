"""Versions typed into workflows must match pyproject.toml.

The boot jobs install the built wheel with pip and name a few packages again.
Dependabot does not edit those lines, so a bump left them contradicting the
wheel and the job failed with ResolutionImpossible.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_PIN = re.compile(r"([A-Za-z][A-Za-z0-9_.-]*)==([0-9][0-9A-Za-z.]*)")


def test_workflow_pins_match_pyproject():
    declared = dict(_PIN.findall((ROOT / "pyproject.toml").read_text(encoding="utf-8")))
    typed = [
        (path.name, name, version)
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        for name, version in _PIN.findall(path.read_text(encoding="utf-8"))
        if name in declared
    ]
    assert typed, "no pinned install found in the workflows; update this test"
    stale = [
        f"{file}: {name}=={version}, pyproject.toml has {declared[name]}"
        for file, name, version in typed
        if version != declared[name]
    ]
    assert not stale, "\n".join(stale)
