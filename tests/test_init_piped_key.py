"""``openkb init`` in a script: the key question and the documented command (#648)."""

import re
import shlex
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from openkb.cli import cli

README = Path(__file__).parents[1] / "examples" / "configuration" / "README.md"
NOTICE = "was taken as the LLM API key"


@pytest.fixture(autouse=True)
def workdir(tmp_path, monkeypatch):
    """An empty current directory and a throw-away global config folder."""
    folder = tmp_path / "global"
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", folder)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", folder / "global.yaml")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _init(*args: str, piped: str, tty: bool = False) -> str:
    with patch("openkb.cli._stdin_is_tty", return_value=tty):
        result = CliRunner().invoke(cli, ["init", *args], input=piped)
    assert result.exit_code == 0, result.output
    return result.output


def test_piped_line_is_named_as_the_key_without_its_value(workdir):
    output = _init(piped="value-from-the-pipe\n")
    assert NOTICE in output
    assert "value-from-the-pipe" not in output
    # The line is still read as before.
    assert (workdir / ".env").read_text(encoding="utf-8") == "LLM_API_KEY=value-from-the-pipe\n"


def test_no_notice_for_an_empty_line(workdir):
    assert NOTICE not in _init(piped="\n")


def test_no_notice_in_a_terminal():
    assert NOTICE not in _init(piped="\ntyped-key\n\n", tty=True)


def test_documented_script_command_sets_model_and_language(workdir):
    text = README.read_text(encoding="utf-8")
    commands = re.findall(r"`(?:(echo)|printf '([^']*)') \| openkb init([^`]*)`", text)
    assert commands
    for echo, printed, args in commands:
        piped = "\n" if echo else printed.replace("\\n", "\n")
        _init(*shlex.split(args), piped=piped)
        config = yaml.safe_load((workdir / ".openkb" / "config.yaml").read_text(encoding="utf-8"))
        assert config == {"model": "gpt-5.4", "language": "en"}
        assert not (workdir / ".env").exists()
