"""The check that loads every module on each supported Python (#1018)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import openkb

_SCRIPT = Path(openkb.__file__).resolve().parents[1] / "scripts" / "import_check.py"


def _check(root: Path, files: dict[str, str]) -> subprocess.CompletedProcess[str]:
    base = {"openkb/__init__.py": "", "openkb/fine.py": "import json\n"}
    for name, text in {**base, **files}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    command = [sys.executable, str(_SCRIPT), str(root)]
    return subprocess.run(command, capture_output=True, text=True)


def _broken(result: subprocess.CompletedProcess[str]) -> list[str]:
    assert result.returncode == 1, result.stdout + result.stderr
    lines = result.stdout.split("BROKEN:\n", 1)[1].splitlines()
    return [line.strip().split(":")[0] for line in lines]


def test_a_sound_package_passes(tmp_path):
    result = _check(tmp_path, {})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 modules tried" in result.stdout


@pytest.mark.parametrize(
    "path", ["openkb/sub/bad.py", "openkb/__main__.py", "tests/bad.py", "scripts/bad.py"]
)
def test_a_syntax_error_is_named(tmp_path, path):
    assert _broken(_check(tmp_path, {path: "def (:\n"})) == [path]


@pytest.mark.parametrize(
    "text",
    [
        "import no_such_package_of_this_test\n",
        "from json import no_such_name\n",
        "raise RuntimeError('at import')\n",
        "raise SystemExit(0)\n",
        # The extra is there, but a part of it is not: not allowed.
        "raise ModuleNotFoundError('x', name='msal.nothing')\n",
        "raise ImportError('x', name='msal')\n",
    ],
)
def test_a_module_that_does_not_import_is_named(tmp_path, text):
    # In a folder without `__init__.py` too, and the check goes on after it.
    files = {"openkb/bare/bad.py": text, "openkb/last.py": "import no_such_package_too\n"}
    assert _broken(_check(tmp_path, files)) == ["openkb.bare.bad", "openkb.last"]


def test_a_missing_optional_extra_is_allowed(tmp_path):
    # Raised by hand: a developer may have the real package installed.
    text = "raise ModuleNotFoundError('x', name='msal')\n"
    result = _check(tmp_path, {"openkb/cloud.py": text})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipped openkb.cloud: the optional package msal" in result.stdout


def test_a_program_entry_is_not_started(tmp_path):
    result = _check(tmp_path, {"openkb/__main__.py": "raise SystemExit(3)\n"})
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_wrong_place_is_not_a_pass(tmp_path):
    command = [sys.executable, str(_SCRIPT), str(tmp_path)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1
    assert "no module found" in result.stdout
