"""Small findings of the review of command line and settings (#573)."""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from click.testing import CliRunner

from openkb import config
from openkb.cli import _setup_llm_key, cli, get_kb_status, initialize_kb
from openkb.locks import kb_ingest_lock_held
from openkb.stored_settings import NEVER


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """Own global settings, own KB root and a clean copy of the environment."""
    global_dir = tmp_path / "global"
    monkeypatch.setattr(config, "GLOBAL_CONFIG_DIR", global_dir)
    monkeypatch.setattr(config, "GLOBAL_CONFIG_PATH", global_dir / "global.yaml")
    with patch.dict(os.environ):
        for name in list(os.environ):
            if name.endswith(("_API_KEY", "_API_BASE")):
                del os.environ[name]
        os.environ["OPENKB_KB_ROOT"] = str(tmp_path / "root")
        yield


def _make_kb(path, model="gpt-5.4"):
    (path / ".openkb").mkdir(parents=True)
    for sub in ("sources", "summaries", "concepts", "entities", "reports"):
        (path / "wiki" / sub).mkdir(parents=True)
    (path / ".openkb" / "config.yaml").write_text(f"model: {model}\n", encoding="utf-8")
    (path / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return path


def _add_doc(kb, name="notes", file_hash="abc"):
    hashes_file = kb / ".openkb" / "hashes.json"
    hashes = json.loads(hashes_file.read_text(encoding="utf-8"))
    hashes[file_hash] = {"name": f"{name}.md", "doc_name": name, "type": "md"}
    hashes_file.write_text(json.dumps(hashes), encoding="utf-8")
    for sub in ("sources", "summaries"):
        (kb / "wiki" / sub / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")


# --- warning about a missing key ---------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "ollama/gemma4:12b",
        "ollama_chat/gemma4:31b",
        "bedrock/eu.anthropic.claude-sonnet-4-6",
        "vertex_ai/gemini-2.5-pro",
    ],
)
def test_no_key_warning_for_providers_without_a_key(tmp_path, capsys, model):
    _setup_llm_key(_make_kb(tmp_path / "kb", model))
    assert "No LLM API key" not in capsys.readouterr().out


def test_no_key_warning_for_gemini_with_google_api_key(tmp_path, capsys):
    os.environ["GOOGLE_API_KEY"] = "made-up"
    _setup_llm_key(_make_kb(tmp_path / "kb", "gemini/gemini-2.5-pro"))
    assert "No LLM API key" not in capsys.readouterr().out


# --- typing mistake in config.yaml -------------------------------------------


@pytest.mark.parametrize("which", ["kb", "global"])
def test_yaml_mistake_names_file_and_line(tmp_path, which):
    kb = _make_kb(tmp_path / "kb")
    bad = kb / ".openkb" / "config.yaml" if which == "kb" else config.GLOBAL_CONFIG_PATH
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("model: gpt-5.4\nlanguage: 'en\n", encoding="utf-8")

    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "query", "hello"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert str(bad) in result.output
    assert "line " in result.output


# --- pageindex_threshold written as text -------------------------------------


@pytest.mark.parametrize("loader", ["effective", "plain"])
def test_threshold_as_text_is_a_number(tmp_path, loader):
    kb = _make_kb(tmp_path / "kb")
    path = kb / ".openkb" / "config.yaml"
    path.write_text("pageindex_threshold: '7'\n", encoding="utf-8")
    loaded = (
        config.resolve_effective_config(kb)[0]
        if loader == "effective"
        else config.load_config(path)
    )
    assert loaded["pageindex_threshold"] == 7


def test_threshold_that_is_no_number_never_means_a_lower_one(tmp_path):
    """The global 30 could upload a document that the unknown value kept here (#968)."""
    kb = _make_kb(tmp_path / "kb")
    config.save_global_config({"pageindex_threshold": 30})
    (kb / ".openkb" / "config.yaml").write_text("pageindex_threshold: many\n", encoding="utf-8")
    effective, sources = config.resolve_effective_config(kb)
    assert effective["pageindex_threshold"] == NEVER
    assert sources["pageindex_threshold"] == "kb"


# --- alias and root knowledge base with one name -----------------------------


def test_name_leads_to_the_listed_knowledge_base(tmp_path):
    root_kb = _make_kb(tmp_path / "root" / "notes")
    other = _make_kb(tmp_path / "elsewhere" / "work")
    config.register_kb_alias("notes", other)

    assert config.resolve_kb_alias("notes") == root_kb.resolve()

    result = CliRunner().invoke(cli, ["delete-kb", "notes", "--yes"])
    assert result.exit_code == 0, result.output
    assert not root_kb.exists()
    assert other.exists()


# --- status in the web interface ---------------------------------------------


def test_web_status_counts_entities_long_documents_and_compile_time(tmp_path):
    kb = _make_kb(tmp_path / "kb")
    (kb / "wiki" / "sources" / "short.md").write_text("x", encoding="utf-8")
    (kb / "wiki" / "sources" / "long.json").write_text("[]", encoding="utf-8")
    summary = kb / "wiki" / "summaries" / "short.md"
    entity = kb / "wiki" / "entities" / "someone.md"
    for page, mtime in ((summary, 1_000_000_000), (entity, 1_500_000_000)):
        page.write_text("x", encoding="utf-8")
        os.utime(page, (mtime, mtime))

    status = get_kb_status(kb)

    assert status["directories"]["entities"] == 1
    assert status["directories"]["sources"] == 2
    assert status["last_compile"].startswith("2017-07-1")


# --- recompile in the web interface ------------------------------------------


@pytest.mark.parametrize("kind", ["short", "long"])
def test_web_recompile_uses_the_concurrency_setting(tmp_path, kind):
    import asyncio

    from openkb.cli import iter_recompile

    kb = _make_kb(tmp_path / "kb")
    (kb / ".openkb" / "config.yaml").write_text("concurrency: 2\n", encoding="utf-8")
    _add_doc(kb)
    if kind == "long":
        hashes = {"abc": {"doc_name": "notes", "type": "long_pdf", "doc_id": "d1"}}
        (kb / ".openkb" / "hashes.json").write_text(json.dumps(hashes), encoding="utf-8")

    async def run():
        return [event async for event in iter_recompile(kb, "notes")]

    with (
        patch(f"openkb.agent.compiler.compile_{kind}_doc", new=AsyncMock()) as compile_doc,
        patch("openkb.cli._setup_llm_key"),
    ):
        asyncio.run(run())

    assert compile_doc.await_args.kwargs["max_concurrency"] == 2


# --- creating a knowledge base in the web interface --------------------------


def test_web_creation_keeps_the_default_knowledge_base(tmp_path):
    from openkb.api_helpers import _init_kb_for_api

    mine = _make_kb(tmp_path / "mine")
    config.register_kb(mine)

    _init_kb_for_api(tmp_path / "new", "new", model=None, api_key=None, openai_api_base=None)

    assert config.load_global_config()["default_kb"] == str(mine.resolve())
    assert config.resolve_kb_alias("new") == (tmp_path / "new").resolve()


def test_web_creation_hides_no_other_knowledge_base(tmp_path, monkeypatch):
    """One made with the command line is listed by the name of its folder."""
    from openkb.api_helpers import _init_kb_for_api

    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path / "root"))
    mine = _make_kb(tmp_path / "Documents" / "notes")
    config.register_kb(mine)
    new = tmp_path / "root" / "notes"
    empty = {"model": None, "api_key": None, "openai_api_base": None}

    with pytest.raises(ValueError, match="Another knowledge base has the name notes"):
        _init_kb_for_api(new, "notes", **empty)

    assert not new.exists()
    assert config.resolve_kb_alias("notes") == mine.resolve()
    _init_kb_for_api(tmp_path / "root" / "other", "other", **empty)


def test_web_creation_sets_a_default_when_there_is_none(tmp_path):
    initialize_kb(tmp_path / "new")
    assert config.load_global_config()["default_kb"] == str((tmp_path / "new").resolve())


# --- .env of the server ------------------------------------------------------


def test_web_creation_does_not_copy_the_server_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "LLM_API_KEY=made-up-server-key\nDATABASE_PASSWORD=made-up\n", encoding="utf-8"
    )

    initialize_kb(tmp_path / "plain")
    initialize_kb(tmp_path / "own", api_key="made-up-own-key")

    plain = (tmp_path / "plain" / ".env").read_text(encoding="utf-8")
    own = (tmp_path / "own" / ".env").read_text(encoding="utf-8")
    assert "made-up" not in plain
    assert "LLM_API_KEY=made-up-own-key" in own
    assert "DATABASE_PASSWORD" not in own


def test_server_reads_the_env_of_its_folder(tmp_path, monkeypatch):
    """Without the copy, a new knowledge base takes the key from the server."""
    pytest.importorskip("fastapi")
    from openkb.api import create_app

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("LLM_API_KEY=made-up-server-key\n", encoding="utf-8")
    initialize_kb(tmp_path / "new")

    create_app()

    assert config.resolve_credential_bundle(tmp_path / "new").api_key == "made-up-server-key"


# --- no lock while waiting for an answer -------------------------------------


def _answer(seen, kb, answer=True, meanwhile=None):
    def confirm(*_args, **_kwargs):
        seen.append(kb_ingest_lock_held(kb / ".openkb"))
        if meanwhile:
            meanwhile()
        return answer

    return patch("click.confirm", side_effect=confirm)


@pytest.mark.parametrize("command", [["remove", "notes"], ["recompile", "--all"]])
def test_no_lock_while_waiting_for_the_answer(tmp_path, command):
    kb = _make_kb(tmp_path / "kb")
    _add_doc(kb)
    seen: list[bool] = []

    with _answer(seen, kb, answer=False):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), *command])

    assert "Aborted." in result.output, result.output
    assert seen == [False]


def test_remove_stops_when_the_document_changed_meanwhile(tmp_path):
    kb = _make_kb(tmp_path / "kb")
    _add_doc(kb)
    concept = kb / "wiki" / "concepts" / "idea.md"

    def another_add():
        concept.write_text("---\nsources: [summaries/notes.md]\n---\n# idea\n", encoding="utf-8")

    with _answer([], kb, meanwhile=another_add):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", "notes"])

    assert result.exit_code == 1, result.output
    assert "changed" in result.output
    assert concept.exists()
    assert (kb / "wiki" / "summaries" / "notes.md").exists()


def test_remove_keeps_a_document_added_meanwhile(tmp_path):
    kb = _make_kb(tmp_path / "kb")
    _add_doc(kb)

    with _answer([], kb, meanwhile=lambda: _add_doc(kb, "other", "def")):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", "notes"])

    assert result.exit_code == 0, result.output
    hashes = json.loads((kb / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
    assert list(hashes) == ["def"]


def test_recompile_all_takes_the_documents_present_after_the_answer(tmp_path):
    kb = _make_kb(tmp_path / "kb")
    _add_doc(kb)

    with (
        _answer([], kb, meanwhile=lambda: _add_doc(kb, "other", "def")),
        patch("openkb.agent.compiler.compile_short_doc", new=AsyncMock()) as compile_doc,
        patch("openkb.cli._setup_llm_key"),
    ):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "recompile", "--all"])

    assert compile_doc.await_count == 2, result.output


def test_remove_stops_when_the_knowledge_base_is_deleted_meanwhile(tmp_path):
    import shutil

    kb = _make_kb(tmp_path / "kb")
    _add_doc(kb)

    with _answer([], kb, meanwhile=lambda: shutil.rmtree(kb)):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", "notes"])

    assert result.exit_code == 1, result.output
    assert not kb.exists()


def test_typed_answer_still_removes(tmp_path):
    kb = _make_kb(tmp_path / "kb")
    _add_doc(kb)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", "notes"], input="y\n")
    assert result.exit_code == 0, result.output
    assert yaml.safe_load((kb / ".openkb" / "hashes.json").read_text(encoding="utf-8")) == {}
