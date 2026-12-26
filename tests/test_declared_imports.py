"""Everything ``openkb`` imports is declared in pyproject.toml (#191).

A package that only arrives transitively is not pinned by us: the dependency
that brings it can change or drop it in a release of its own.
"""

from __future__ import annotations

import ast
import re
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")  # Python 3.11+

_ROOT = Path(__file__).resolve().parent.parent


# `google` is a namespace shared by many distributions (protobuf among them);
# the code imports only google.oauth2 from it, which google-auth provides.
_NAMESPACE_PROVIDERS = {"google": "google-auth"}


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared() -> set[str]:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirements = list(project["dependencies"])
    for extra in project["optional-dependencies"].values():
        requirements.extend(extra)
    return {_normalize(re.split(r"[\[=<>~!; ]", r, maxsplit=1)[0]) for r in requirements}


def _imported() -> dict[str, str]:
    """Top-level third-party module -> one file that imports it."""
    found: dict[str, str] = {}
    for path in sorted((_ROOT / "openkb").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                if top and top != "openkb" and top not in sys.stdlib_module_names:
                    found.setdefault(top, str(path.relative_to(_ROOT)))
    return found


def test_every_imported_package_is_declared():
    declared = _declared()
    providers = packages_distributions()
    missing = []
    for module, where in _imported().items():
        # A module absent from this environment belongs to an uninstalled extra;
        # its distribution name cannot be looked up, so it is skipped.
        distributions = providers.get(module, [])
        if module in _NAMESPACE_PROVIDERS:
            distributions = [_NAMESPACE_PROVIDERS[module]]
        names = {_normalize(d) for d in distributions}
        if names and not names & declared:
            missing.append(f"{module} (from {', '.join(sorted(names))}), e.g. {where}")
    assert not missing, f"Imported but not declared in pyproject.toml (#191): {missing}"
