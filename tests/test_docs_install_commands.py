"""Keep the documented dev install command able to collect the test suite.

Regression guard for #169: CONTRIBUTING.md and AGENTS.md told contributors
that ``uv sync --extra dev`` installs everything, but the REST tests import
fastapi, which lives in the ``api`` extra — without it ``pytest`` failed at
collection with ``ModuleNotFoundError: No module named 'fastapi'`` (CI's
comment in .github/workflows/ci.yml already documents the same requirement).
This lint fails whenever a documented dev install command omits the ``api``
extra, the way tests/test_file_size.py guards the module line limit.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent

# The two docs that document the contributor dev setup. User-facing installs
# (README's `pip install openkb`, examples/) serve a different audience and
# are out of scope here.
_DOCS = ("CONTRIBUTING.md", "AGENTS.md")

# Commands live in inline `code spans` and ```fenced blocks``` alike.
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_FENCED_BLOCK = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
# Editable-install extras only: `.[dev,api]`. The dot guards against matching
# package extras like `openkb[web]`, which are not dev installs.
_PIP_EXTRAS = re.compile(r"\.\[([^\]]*)\]")


def _pip_extras(cmd: str) -> list[str]:
    match = _PIP_EXTRAS.search(cmd)
    return [e.strip() for e in match.group(1).split(",")] if match else []


def _install_commands(text: str) -> list[str]:
    """Every documented command that installs this project's own packages."""
    candidates = _CODE_SPAN.findall(text)
    for block in _FENCED_BLOCK.findall(text):
        candidates.extend(block.splitlines())
    return [c.strip() for c in candidates if "uv sync" in c or "pip install" in c]


def _dev_install_commands(commands: list[str]) -> list[str]:
    """The subset that installs the dev tools (and so must carry `api`)."""
    return [cmd for cmd in commands if "--extra dev" in cmd or "dev" in _pip_extras(cmd)]


def _dev_installs_missing_api(commands: list[str]) -> list[str]:
    """Dev install commands that leave out the `api` extra.

    `uv sync --extra dev` must carry `--extra api`; a `pip install` whose
    extras include `dev` must include `api` too. A bare `uv sync` mention
    without extras is prose about the plain command, not a dev install.
    """
    bad = []
    for cmd in commands:
        if "uv sync" in cmd and "--extra dev" in cmd and "--extra api" not in cmd:
            bad.append(cmd)
        extras = _pip_extras(cmd)
        if "pip install" in cmd and "dev" in extras and "api" not in extras:
            bad.append(cmd)
    return bad


def test_commands_are_read_from_spans_and_fenced_blocks():
    text = "run `uv sync --extra dev` or:\n\n```\nuv sync --extra dev --extra api\n```\n"
    assert _install_commands(text) == [
        "uv sync --extra dev",
        "uv sync --extra dev --extra api",
    ]


def test_detector_flags_uv_dev_without_api():
    assert _dev_installs_missing_api(["uv sync --extra dev"]) == ["uv sync --extra dev"]


def test_detector_accepts_uv_dev_with_api():
    assert _dev_installs_missing_api(["uv sync --extra dev --extra api"]) == []


def test_detector_flags_pip_dev_without_api():
    assert _dev_installs_missing_api(['pip install -e ".[dev]"']) == ['pip install -e ".[dev]"']


def test_detector_accepts_pip_dev_with_api():
    assert _dev_installs_missing_api(['pip install -e ".[dev,api]"']) == []


def test_plain_uv_sync_prose_is_not_a_dev_install():
    assert _dev_installs_missing_api(["uv sync"]) == []
    assert _dev_install_commands(["uv sync"]) == []


def test_documented_dev_install_includes_api_extra():
    problems = []
    for doc in _DOCS:
        commands = _install_commands((_REPO_ROOT / doc).read_text(encoding="utf-8"))
        if not _dev_install_commands(commands):
            problems.append(f"{doc}: no dev install command documented (scan would be vacuous)")
        problems.extend(f"{doc}: `{cmd}`" for cmd in _dev_installs_missing_api(commands))
    if problems:
        lines = "\n".join(f"  - {p}" for p in problems)
        raise AssertionError(
            f"Documented dev install commands omit the `api` extra:\n{lines}\n\n"
            "How to fix: document `uv sync --extra dev --extra api` (or "
            '`pip install -e ".[dev,api]"`) — the REST tests import fastapi, '
            "which lives in the `api` extra, and without it pytest fails at "
            "collection with ModuleNotFoundError: fastapi (issue #169; CI "
            "installs the same extras in .github/workflows/ci.yml). If the "
            "docs stop documenting a dev install on purpose, update _DOCS in "
            "this test instead."
        )
