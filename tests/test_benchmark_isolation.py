"""A benchmark run neither reads nor writes the settings of its caller (#781).

The real ``openkb init`` runs here in a child process, with a home folder that
stands for the developer's. No model is needed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from benchmarks import model_suite as ms
from benchmarks import multilingual as ml

INIT = [sys.executable, "-c", "from openkb.cli import cli; cli()"]


@pytest.fixture
def developer(monkeypatch, tmp_path):
    """The developer's home folder: a default knowledge base, a key, a KB in ``OPENKB_DIR``."""
    home = tmp_path / "developer"
    settings = home / ".config" / "openkb"
    settings.mkdir(parents=True)
    kb = home / "my-kb"
    (kb / ".openkb").mkdir(parents=True)
    (settings / "global.yaml").write_text(
        yaml.safe_dump({"default_kb": str(kb), "known_kbs": [str(kb)]}), encoding="utf-8"
    )
    (settings / ".env").write_text("LLM_API_KEY=private\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OPENKB_DIR", str(kb))
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    return home


def _files(home: Path) -> dict[str, bytes]:
    return {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}


def _assert_own_settings(env: dict[str, str], home: Path) -> None:
    assert not Path(env["HOME"]).is_relative_to(home)
    assert env["HOME"] == env["USERPROFILE"]
    assert not [name for name in env if name.startswith("OPENKB_")]
    assert env["LLM_API_KEY"] == "bench-key"


def test_a_pass_of_the_model_suite_leaves_the_settings_alone(monkeypatch, developer):
    before = _files(developer)
    real, seen = ms._run_cli, []

    def run(args, cwd, env):
        seen.append(env)
        if args[1] == "init":
            return real([*INIT, *args[1:]], cwd, env)
        return 0, "", ""

    monkeypatch.setattr(ms, "_run_cli", run)
    ms._run_pipeline_once("http://127.0.0.1:9", "openai", "m", with_queries=False)
    assert _files(developer) == before
    for env in seen:
        _assert_own_settings(env, developer)


def test_the_multilingual_benchmark_leaves_the_settings_alone(monkeypatch, developer, tmp_path):
    before = _files(developer)
    kb = tmp_path / "work" / "kb"
    kb.mkdir(parents=True)
    execute = ml._cli(kb, "openai", "http://127.0.0.1:9")
    code, output = execute([*INIT, "init", "-m", "openai/m", "-l", "en"], 120)
    assert code == 0, output
    assert (kb / ".openkb" / "config.yaml").exists()
    assert _files(developer) == before
    code, output = execute(
        [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"], 60
    )
    _assert_own_settings(json.loads(output), developer)


def test_an_init_that_fails_stops_the_pass(monkeypatch):
    commands = []

    def run(args, cwd, env):
        commands.append(args[1])
        return 1, "", "no space left"

    monkeypatch.setattr(ms, "_run_cli", run)
    with pytest.raises(RuntimeError, match="openkb init failed.*no space left"):
        ms._run_pipeline_once("http://127.0.0.1:9", "openai", "m")
    assert commands == ["init"]


def test_a_key_in_the_environment_is_kept(monkeypatch, tmp_path):
    from benchmarks.cli_run import own_settings_env

    monkeypatch.setenv("LLM_API_KEY", "from-the-caller")
    assert own_settings_env(tmp_path / "home")["LLM_API_KEY"] == "from-the-caller"
