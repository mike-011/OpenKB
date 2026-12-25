"""A command that did not do what it was asked for ends with a code other than 0 (#571)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import click
import pytest
from click.testing import CliRunner

from openkb import config
from openkb.cli import cli

# Commands that work without a knowledge base.
_NO_KB_NEEDED = {"init", "use", "delete-kb", "feedback"}


def _leaf_commands(group: click.Group, prefix: tuple[str, ...] = ()):
    for name, command in sorted(group.commands.items()):
        if isinstance(command, click.Group):
            yield from _leaf_commands(command, (*prefix, name))
        else:
            yield (*prefix, name), command


def _required_args(command: click.Command) -> list[str]:
    """A valid value for everything the command insists on."""
    args: list[str] = []
    for param in command.params:
        if param.required:
            if isinstance(param, click.Option):
                args.append(param.opts[0])
            args.append(param.type.choices[0] if isinstance(param.type, click.Choice) else "x")
    return args


_KB_COMMANDS = [
    pytest.param([*path, *_required_args(command)], id=" ".join(path))
    for path, command in _leaf_commands(cli)
    if path[0] not in _NO_KB_NEEDED
]


@pytest.fixture(autouse=True)
def _own_global_config(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("global")
    monkeypatch.setattr(config, "GLOBAL_CONFIG_DIR", folder)
    monkeypatch.setattr(config, "GLOBAL_CONFIG_PATH", folder / "global.yaml")
    monkeypatch.delenv("OPENKB_DIR", raising=False)


def _run(kb_dir, *args, input=None):
    with patch("openkb.cli._setup_llm_key"):
        return CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), *args], input=input)


def _index(kb_dir, *names, **meta):
    """Register short documents and write their sources."""
    entries = {}
    for name in names:
        entries[f"hash-{name}"] = {"name": f"{name}.md", "doc_name": name, "type": "md", **meta}
        (kb_dir / "wiki" / "sources" / f"{name}.md").write_text("text", encoding="utf-8")
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")


@pytest.mark.parametrize("args", _KB_COMMANDS)
def test_without_a_knowledge_base(args):
    with patch("openkb.cli._find_kb_dir", return_value=None):
        result = CliRunner().invoke(cli, args)
    assert "No knowledge base found" in result.output
    assert result.exit_code == 1


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["use", "nowhere"], "Not a knowledge base"),
        (["delete-kb", "nowhere", "--yes"], "No knowledge base named"),
        (["delete-kb", "../nowhere", "--yes"], "Invalid KB name"),
        (["add", "a.md", "--from-pageindex-cloud", "x"], "not both"),
        (["remove", "nothing"], "No document matching"),
        (["remove", "doc", "--yes"], "matches multiple documents"),
        (["recompile"], "Specify a document name"),
        (["recompile", "doc-a", "--all"], "not both"),
        (["recompile", "nothing"], "No document matching"),
        (["recompile", "doc"], "matches multiple documents"),
        (["chat", "--resume", "nothing"], "No matching session"),
        (["chat", "--resume"], "No previous chat sessions"),
        (["chat", "--delete", "nothing"], "No matching session"),
        (["skill", "validate", "nothing"], "not found"),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else "",
)
def test_wrong_request(kb_dir, args, message):
    _index(kb_dir, "doc-a", "doc-b")
    result = _run(kb_dir, *args)
    assert message in result.output
    assert result.exit_code == 1


def test_add_without_raw_folder(kb_dir):
    (kb_dir / "raw").rmdir()
    result = _run(kb_dir, "add")
    assert "No raw/ directory found" in result.output
    assert result.exit_code == 1


def test_query_failed(kb_dir):
    with patch("openkb.agent.query.run_query", AsyncMock(side_effect=OSError("no route"))):
        result = _run(kb_dir, "query", "why?")
    assert "[ERROR] Query failed: no route" in result.output
    assert result.exit_code == 1


def test_chat_breaks_off(kb_dir):
    with patch("openkb.agent.chat.run_chat", AsyncMock(side_effect=OSError("no route"))):
        result = _run(kb_dir, "chat")
    assert "[ERROR] Chat failed: no route" in result.output
    assert result.exit_code == 1


def test_chat_session_not_deleted(kb_dir):
    with (
        patch("openkb.agent.chat_session.resolve_session_id", return_value="s1"),
        patch("openkb.agent.chat_session.delete_session", return_value=False),
    ):
        result = _run(kb_dir, "chat", "--delete", "s1")
    assert "Could not delete session" in result.output
    assert result.exit_code == 1


def test_knowledge_lint_failed(kb_dir):
    _index(kb_dir, "doc-a")
    with patch("openkb.agent.linter.run_knowledge_lint", AsyncMock(side_effect=OSError("down"))):
        result = _run(kb_dir, "lint")
    assert "Knowledge lint failed: down" in result.output
    assert list((kb_dir / "wiki" / "reports").glob("lint_*.md"))  # still written
    assert result.exit_code == 1


def test_remove_could_not_clean_up_pageindex(kb_dir):
    _index(kb_dir, "doc-a")
    failed = SimpleNamespace(
        name="doc-a.md", lint_files_changed=0, pageindex_message=None, pageindex_error="locked"
    )
    with patch("openkb.cli._execute_remove_plan", return_value=failed):
        result = _run(kb_dir, "remove", "doc-a", "--yes")
    assert "PageIndex cleanup failed: locked" in result.output
    assert result.exit_code == 1


def test_recompile_goes_on_after_a_failed_document(kb_dir):
    _index(kb_dir, "doc-a", "doc-b")
    compile_doc = AsyncMock(side_effect=[OSError("down"), None])
    with patch("openkb.agent.compiler.compile_short_doc", compile_doc):
        result = _run(kb_dir, "recompile", "--all", "--yes")
    assert "recompiled 1, partial 0, skipped 1" in result.output
    assert result.exit_code == 1


def test_recompile_without_source(kb_dir):
    _index(kb_dir, "doc-a")
    (kb_dir / "wiki" / "sources" / "doc-a.md").unlink()
    result = _run(kb_dir, "recompile", "doc-a")
    assert "missing source" in result.output
    assert result.exit_code == 1


def test_recompile_partial(kb_dir):
    from openkb.agent.compiler import CompileOutcome

    _index(kb_dir, "doc-a")
    outcome = CompileOutcome(complete=False, missing_concepts=["a"], missing_entities=[])
    with patch("openkb.agent.compiler.compile_short_doc", AsyncMock(return_value=outcome)):
        result = _run(kb_dir, "recompile", "doc-a")
    assert "partial 1" in result.output
    assert result.exit_code == 1


def test_skill_eval_with_failed_calls(kb_dir):
    from openkb.skill.evaluator import EvalPrompt, EvalResult

    skill = kb_dir / "output" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\n", encoding="utf-8")
    prompt = EvalPrompt(question="why?", expected="trigger")
    error = SimpleNamespace(prompt=prompt, reason="down")
    evaluation = EvalResult(prompts=[prompt], trigger_errors=[error])
    with patch("openkb.skill.evaluator.run_eval", AsyncMock(return_value=evaluation)):
        result = _run(kb_dir, "skill", "eval", "demo")
    assert "1 trigger and 0 coverage grader call(s) failed" in result.output
    assert result.exit_code == 1


@pytest.mark.parametrize(
    ("args", "answer", "message"),
    [
        (["remove", "doc-a"], "n\n", "Aborted."),
        (["recompile", "--all"], "n\n", "Aborted."),
        (["remove", "doc-a", "--dry-run"], None, "nothing modified"),
        (["add"], None, "No supported files found"),
        (["chat", "--list"], None, "No chat sessions yet"),
        (["skill", "validate"], None, "No skills found"),
        (["fts", "search", "zebra"], None, "No full-text hits"),
        (["visualize", "--no-open"], None, "No wiki pages to visualize"),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else "",
)
def test_answer_no_and_nothing_to_do_stay_zero(kb_dir, args, answer, message):
    _index(kb_dir, "doc-a")
    if args[0] == "visualize":
        (kb_dir / "wiki" / "sources" / "doc-a.md").unlink()
    result = _run(kb_dir, *args, input=answer)
    assert message in result.output
    assert result.exit_code == 0


@pytest.mark.parametrize("args", [["lint"], ["recompile", "--all"], ["list"]], ids=" ".join)
def test_empty_knowledge_base_stays_zero(kb_dir, args):
    result = _run(kb_dir, *args)
    assert "indexed yet" in result.output
    assert result.exit_code == 0


def test_delete_kb_not_confirmed_stays_zero(kb_dir):
    config.register_kb(kb_dir)
    result = CliRunner().invoke(cli, ["delete-kb", kb_dir.name], input="no\n")
    assert "aborted" in result.output
    assert kb_dir.is_dir()
    assert result.exit_code == 0
