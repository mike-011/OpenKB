"""``openkb init`` and ``initialize_kb`` leave the global defaults in effect (#572)."""

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

import openkb.config as config_mod
from openkb.cli import cli, initialize_kb
from openkb.config import DEFAULT_CONFIG, resolve_effective_config

GLOBAL = {"model": "anthropic/claude-sonnet-4-6", "language": "ru", "pageindex_threshold": 50}


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """An empty current directory and a throw-away global config folder."""
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_DIR", global_dir)
    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_PATH", global_dir / "global.yaml")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _set_global(**values) -> None:
    path = config_mod.GLOBAL_CONFIG_PATH
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(yaml.safe_dump({**data, **values}), encoding="utf-8")


def _init(*args: str, answers: str, tty: bool = True) -> str:
    with patch("openkb.cli._stdin_is_tty", return_value=tty):
        result = CliRunner().invoke(cli, ["init", *args], input=answers)
    assert result.exit_code == 0, result.output
    return result.output


def _own(kb: Path) -> dict:
    return yaml.safe_load((kb / ".openkb" / "config.yaml").read_text(encoding="utf-8"))


def _effective(kb: Path) -> dict:
    effective = resolve_effective_config(kb)[0]
    return {key: effective[key] for key in GLOBAL}


def test_init_offers_the_global_values(workdir):
    _set_global(**GLOBAL)
    output = _init(answers="\n\n\n")
    assert "Model (enter for default anthropic/claude-sonnet-4-6)" in output
    assert "Wiki language (enter for default ru)" in output


def test_init_offers_the_built_in_values_without_global_ones(workdir):
    output = _init(answers="\n\n\n")
    assert f"Model (enter for default {DEFAULT_CONFIG['model']})" in output
    assert f"Wiki language (enter for default {DEFAULT_CONFIG['language']})" in output
    assert _effective(workdir) == {key: DEFAULT_CONFIG[key] for key in GLOBAL}


@pytest.mark.parametrize("tty", [True, False])
def test_init_with_enter_follows_the_global_values(workdir, tty):
    _set_global(**GLOBAL)
    _init(answers="\n\n\n", tty=tty)
    assert _own(workdir) == {}
    assert _effective(workdir) == GLOBAL

    _set_global(language="ko")  # a later change reaches the knowledge base too
    assert _effective(workdir) == {**GLOBAL, "language": "ko"}


def test_init_writes_only_the_typed_answer(workdir):
    _set_global(**GLOBAL)
    _init(answers="\n\nfr\n")
    assert _own(workdir) == {"language": "fr"}


def test_init_writes_a_typed_answer_equal_to_the_default(workdir):
    # Typing the value is a choice: a later global change must not replace it.
    _set_global(**GLOBAL)
    _init(answers="\n\nru\n")
    assert _own(workdir) == {"language": "ru"}


def test_init_writes_only_the_given_flag(workdir):
    _set_global(**GLOBAL)
    _init("--model", "gpt-5.4", answers="\n\n")
    assert _own(workdir) == {"model": "gpt-5.4"}


def test_initialize_kb_follows_the_global_values(workdir):
    _set_global(**GLOBAL)
    initialize_kb(workdir / "kb")
    assert _own(workdir / "kb") == {}
    assert _effective(workdir / "kb") == GLOBAL


def test_initialize_kb_writes_only_the_given_model(workdir):
    _set_global(**GLOBAL)
    initialize_kb(workdir / "kb", model="gpt-5.4")
    assert _own(workdir / "kb") == {"model": "gpt-5.4"}
    assert _effective(workdir / "kb") == {**GLOBAL, "model": "gpt-5.4"}
