"""Gate the exact-pin dependency policy (AGENTS.md hard invariant).

AGENTS.md: "Deps are pinned **exactly** (supply-chain caution)". A range or a
bare name lets a pip-based install re-resolve on every run — the `container-smoke`
and `web-e2e` CI jobs install the built wheel and bypass uv.lock entirely; the
incident that motivated the rule is written up in docs/dependency-pins.md.

This gate checks every install-time requirement declared in pyproject.toml: the
core `project.dependencies` list and each `project.optional-dependencies` extra.
Each requirement must carry exactly one `==<version>` clause. The single
exemption is the self-referential extra alias (`openkb[web]` in the `api`
extra): it points at this project's own `web` extra and cannot carry a version.

Failure messages carry remediation (rule + why + how to fix) so the guidance
lands directly in agent context.
"""

from __future__ import annotations

import re
from pathlib import Path

import openkb

_PKG = Path(openkb.__file__).resolve().parent
_PYPROJECT = _PKG.parent / "pyproject.toml"

try:
    import tomllib
except ModuleNotFoundError:  # stdlib tomllib arrived in 3.11; kept for older interpreters
    import tomli as tomllib  # pragma: no cover - not reached on a supported version

# name[extras]==version with exactly one `==` clause. Anything else — a range
# operator, a bare name, a second clause after a comma — fails to match.
_EXACT_PIN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*" r"(\[[A-Za-z0-9._,-]+\])?" r"==[A-Za-z0-9][A-Za-z0-9.!+_-]*$"
)
# name[extras] with no version clause at all (candidate for the self alias).
_BARE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?$")


def _unpinned(requirements: list[str], project_name: str) -> list[str]:
    """Return the requirements that are not exact `==` pins.

    A bare `project_name[extras]` entry is exempt: it is the self-referential
    extra alias. Everything else must full-match `name[extras]==version`; an
    environment marker (`; ...`) is allowed only after an exact pin.
    """
    bad = []
    for req in requirements:
        head = req.strip().split(";", 1)[0]  # drop any environment marker
        head = re.sub(r"\s+", "", head)  # whitespace is insignificant in a spec
        if _EXACT_PIN.fullmatch(head):
            continue
        if _BARE.fullmatch(head) and head.split("[", 1)[0].lower() == project_name.lower():
            continue
        bad.append(req.strip())
    return bad


def _requirement_groups(data: dict) -> dict[str, list[str]]:
    project = data.get("project", {})
    groups = {"project.dependencies": list(project.get("dependencies", []))}
    for extra, reqs in sorted(project.get("optional-dependencies", {}).items()):
        groups[f"project.optional-dependencies.{extra}"] = list(reqs)
    return groups


def test_exact_pin_passes():
    assert _unpinned(["tenacity==9.2.1", "httpx==0.28.1"], "openkb") == []


def test_exact_pin_with_extras_passes():
    assert _unpinned(["markitdown[docx,pptx,xlsx,xls]==0.1.8b1"], "openkb") == []


def test_pre_release_and_dev_versions_pass():
    reqs = ["pageindex==0.3.0.dev3", "markitdown==0.1.8b1", "pytest==9.0.3"]
    assert _unpinned(reqs, "openkb") == []


def test_range_specifier_is_flagged():
    for req in ["tenacity>=9.2.1", "foo~=1.0", "foo<=2.0", "foo!=1.0", "foo>1,<2"]:
        assert _unpinned([req], "openkb") == [req]


def test_bare_requirement_is_flagged():
    for req in ["httpx", "hatchling", "foo[bar]"]:
        assert _unpinned([req], "openkb") == [req]


def test_multi_clause_specifier_is_flagged():
    # Contains `==` but also a second clause — not a single exact pin.
    assert _unpinned(["foo==1.0,!=2.0"], "openkb") == ["foo==1.0,!=2.0"]


def test_self_extra_alias_is_exempt_only_for_the_project_itself():
    assert _unpinned(["openkb[web]"], "openkb") == []
    assert _unpinned(["otherpkg[web]"], "openkb") == ["otherpkg[web]"]


def test_environment_marker_keeps_the_pin_rule():
    assert _unpinned(['foo==1.0; python_version < "3.11"'], "openkb") == []
    ranged = 'foo>=1.0; python_version < "3.11"'
    assert _unpinned([ranged], "openkb") == [ranged]


def test_every_dependency_is_pinned_exactly():
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    project_name = data["project"]["name"]
    groups = _requirement_groups(data)
    checked = 0
    violations: list[str] = []
    for group, reqs in groups.items():
        checked += len(reqs)
        violations.extend(f"  - {group}: {req!r}" for req in _unpinned(reqs, project_name))
    assert checked, f"no requirements found in {_PYPROJECT} — the scan would be vacuous"
    if violations:
        raise AssertionError(
            "These requirements are not exact `==` pins:\n" + "\n".join(violations) + "\n\n"
            "How to fix: pin each one with a single `==<version>` clause (the version "
            "uv.lock already resolves is a good choice), or remove the entry if nothing "
            "imports it. A range (`>=`, `~=`) or a bare name re-resolves on every "
            "pip-based install — the container-smoke and web-e2e CI jobs bypass uv.lock "
            '— and defeats the supply-chain policy in AGENTS.md ("Deps are pinned '
            'exactly"). See docs/dependency-pins.md.'
        )
