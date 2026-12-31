"""What counts as a knowledge base: ``.openkb`` with its settings file (#567).

``~/.openkb/skills/`` holds the user's own skills. It must not turn the home
folder into a knowledge base.
"""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb import config
from openkb.cli import cli, initialize_kb


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throw-away home folder with ``~/.openkb/skills/`` and no default KB."""
    home = tmp_path / "home"
    (home / ".openkb" / "skills" / "my-skill").mkdir(parents=True)
    (home / ".openkb" / "skills" / "my-skill" / "SKILL.md").write_text("# mine\n")
    (home / "docs").mkdir()
    global_dir = home / ".config" / "openkb"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("OPENKB_DIR", raising=False)
    monkeypatch.setattr(config, "GLOBAL_CONFIG_DIR", global_dir)
    monkeypatch.setattr(config, "GLOBAL_CONFIG_PATH", global_dir / "global.yaml")
    monkeypatch.chdir(home / "docs")
    return home


@pytest.fixture
def real_kb(home):
    """An initialized knowledge base, registered as the default one."""
    kb = home / "real"
    initialize_kb(kb, model="gpt-4o-mini")
    return kb


def _run(*args, **kwargs):
    return CliRunner().invoke(cli, list(args), **kwargs)


def _default_kb():
    return config.load_global_config().get("default_kb")


def test_add_below_home_uses_the_default_kb(home, real_kb, monkeypatch):
    doc = home / "docs" / "a.md"
    doc.write_text("# A\n")
    used = []

    def fake_add(path, kb_dir, *args, **kwargs):
        used.append(Path(kb_dir))
        return "added"

    monkeypatch.setattr("openkb.cli.add_single_file", fake_add)
    result = _run("add", str(doc))
    assert used == [real_kb], result.output
    assert not (home / "raw").exists()
    assert not (home / "wiki").exists()


def test_status_below_home_without_a_kb(home):
    assert "No knowledge base found" in _run("status").output


def test_folder_with_settings_is_still_found_from_below(home, real_kb, monkeypatch):
    other = home / "other"
    initialize_kb(other, model="gpt-4o-mini")
    config.register_kb(real_kb)
    monkeypatch.chdir(other / "wiki")
    assert str(other) in _run("status").output


@pytest.mark.parametrize("how", ["option", "env", "default"])
def test_named_folder_without_settings_is_no_kb(home, monkeypatch, how):
    args = ["status"]
    if how == "option":
        args = ["--kb-dir", str(home), "status"]
    elif how == "env":
        monkeypatch.setenv("OPENKB_DIR", str(home))
    else:
        # Outside the home folder, so that only the default can lead to it.
        elsewhere = home.parent / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        config.register_kb(home)
    assert "No knowledge base found" in _run(*args).output


def test_use_refuses_a_folder_without_settings(home, real_kb):
    assert "Not a knowledge base" in _run("use", str(home)).output
    assert _default_kb() == str(real_kb)


def test_init_in_home_keeps_the_skills(home, monkeypatch):
    monkeypatch.chdir(home)
    result = _run("init", "--model", "gpt-4o-mini", "--language", "en", input="\n")
    assert "Knowledge base initialized." in result.output, result.output
    assert (home / ".openkb" / "config.yaml").is_file()
    assert (home / ".openkb" / "skills" / "my-skill" / "SKILL.md").read_text() == "# mine\n"
    assert "already initialized" in _run("init", input="\n").output


def test_initialize_kb_in_home_keeps_the_skills(home):
    initialize_kb(home, model="gpt-4o-mini")
    assert (home / ".openkb" / "config.yaml").is_file()
    assert (home / ".openkb" / "skills" / "my-skill" / "SKILL.md").read_text() == "# mine\n"
    with pytest.raises(FileExistsError, match="already initialized"):
        initialize_kb(home, model="gpt-4o-mini")


def test_init_does_not_wipe_a_kb_that_lost_its_settings(real_kb, monkeypatch):
    """The document list is still there: a new start would empty list and index."""
    hashes = real_kb / ".openkb" / "hashes.json"
    hashes.write_text(json.dumps({"abc": {"name": "a.md"}}))
    index = real_kb / "wiki" / "index.md"
    index.write_text("# My index\n")
    (real_kb / ".openkb" / "config.yaml").unlink()
    monkeypatch.chdir(real_kb)

    assert "config.yaml is missing" in _run("init", input="\n").output
    with pytest.raises(FileExistsError, match="config.yaml is missing"):
        initialize_kb(real_kb)
    assert json.loads(hashes.read_text()) == {"abc": {"name": "a.md"}}
    assert index.read_text() == "# My index\n"


@pytest.mark.parametrize("how", ["below", "option", "default"])
def test_a_kb_that_lost_its_settings_is_named(home, real_kb, monkeypatch, how):
    """It is passed over, so an add there goes to the default one or nowhere (#877)."""
    lost = home / "lost"
    initialize_kb(lost, model="gpt-4o-mini")
    (lost / ".openkb" / "config.yaml").unlink()
    args = ["remove", "a.md"]
    if how == "below":
        monkeypatch.chdir(lost / "wiki")
    elif how == "option":
        args = ["--kb-dir", str(lost), *args]
    else:
        config.register_kb(lost)

    result = _run(*args)

    assert result.output.count(f"[WARN] {lost} is not used: ") == 1, result.output
    assert ".openkb/config.yaml is missing" in result.output


@pytest.mark.parametrize("name", ["index.md", "log.md", "AGENTS.md"])
def test_init_does_not_replace_a_wiki_next_to_a_folder_without_settings(tmp_path, home, name):
    """No settings and no document list, but a wiki: init would write an empty one over it."""
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "pageindex.db").write_bytes(b"")
    (kb / "wiki").mkdir()
    page = kb / "wiki" / name
    page.write_text("мій\n", encoding="utf-8")

    result = _run("--kb-dir", str(kb), "init", "--model", "gpt-4o-mini", input="\n")
    assert f"wiki/{name}, but .openkb/config.yaml is missing" in result.output
    with pytest.raises(FileExistsError, match="config.yaml is missing"):
        initialize_kb(kb)
    assert page.read_text(encoding="utf-8") == "мій\n"
    assert not (kb / ".openkb" / "config.yaml").exists()

    # The advice of the message works.
    (kb / ".openkb" / "config.yaml").touch()
    assert str(kb) in _run("--kb-dir", str(kb), "status").output
