"""Folder names as PowerShell 5 passes them on (#492)."""

from __future__ import annotations

import sys
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.cli import cli


def _use(path):
    with patch("openkb.cli.register_kb") as register:
        CliRunner().invoke(cli, ["use", str(path)])
    return [call.args[0] for call in register.call_args_list]


def test_a_stray_quote_is_ignored(tmp_path):
    kb = tmp_path / "my docs"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").touch()
    assert _use(f'{kb}"') == [kb]


@pytest.mark.skipif(sys.platform == "win32", reason="not a valid name on Windows")
def test_only_one_trailing_quote_is_removed(tmp_path):
    kb = tmp_path / 'my docs"'
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").touch()
    assert _use(f'{kb}"') == [kb]


@pytest.mark.skipif(sys.platform == "win32", reason="not a valid name on Windows")
def test_a_real_quote_in_the_name_is_kept(tmp_path):
    for name in ("docs", 'docs"'):
        (tmp_path / name / ".openkb").mkdir(parents=True)
        (tmp_path / name / ".openkb" / "config.yaml").touch()
    assert _use(tmp_path / 'docs"') == [tmp_path / 'docs"']


def test_add_finds_the_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "my docs").mkdir()
    with patch("openkb.cli.register_kb"):
        CliRunner().invoke(cli, ["init"], input="\n")
    result = CliRunner().invoke(cli, ["add", 'my docs"'])
    assert "does not exist" not in result.output
    assert "No supported files" in result.output
