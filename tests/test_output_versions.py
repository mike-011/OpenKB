"""No run of ``skill new`` / ``deck new`` loses the user's work (#752, #753, #757, #758).

A stand-in for the model calls the real write tools of the agent; everything
around it is the real code.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from agents.tool_context import ToolContext
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import cli
from openkb.locks import kb_ingest_lock
from openkb.skill.generator import Generator
from openkb.skill.workspace import OutputConflictError, new_draft, publish_draft

KINDS = ["skill", "deck"]
MAIN = {"skill": "output/skills/one/SKILL.md", "deck": "output/decks/one/index.html"}


def _text(kind: str, mark: str) -> str:
    if kind == "skill":
        return (
            f"---\nname: one\ndescription: What the skill called {mark} is for.\n---\n\n# {mark}\n"
        )
    slides = "".join(
        f'<section class="slide" data-type="{t}">{mark}</section>'
        for t in ("cover", "thesis", "quote", "data", "thesis", "compare", "chapter", "closing")
    )
    return f"<!doctype html><html><body>{slides}</body></html>"


async def _call(agent, name: str, **arguments: str) -> str:
    tool = next(t for t in agent.tools if t.name == name)
    text = json.dumps(arguments)
    context = ToolContext(None, tool_name=name, tool_call_id="1", tool_arguments=text)
    return str(await tool.on_invoke_tool(context, text))


async def _write_main(agent, kind: str, text: str) -> None:
    if kind == "skill":
        answer = await _call(agent, "write_skill_file", path="SKILL.md", content=text)
    else:
        path = agent.instructions.split("write_file call): ")[1].split("\n")[0]
        answer = await _call(agent, "write_file", path=path, content=text)
    assert answer.startswith("Written:"), answer


def _model(kind: str, mark: str | None, error: BaseException | None = None):
    """The model writes one version (``mark``), or nothing, and may then fail."""

    async def run(agent, seed, **kwargs):
        if mark is not None:
            await _write_main(agent, kind, _text(kind, mark))
        if error is not None:
            raise error

    return patch("agents.Runner.run", new=run)


@pytest.fixture
def kb(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "kb"
    (root / ".openkb").mkdir(parents=True)
    (root / ".openkb" / "config.yaml").write_text("model: openai/gpt-4o\n", encoding="utf-8")
    (root / "wiki" / "concepts").mkdir(parents=True)
    (root / "wiki" / "concepts" / "a.md").write_text("# A\n", encoding="utf-8")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    return root


def _cli(kb: Path, *args: str):
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def _new(kb: Path, kind: str, mark: str | None, *args: str, error=None, name: str = "one"):
    with _model(kind, mark, error):
        return _cli(kb, kind, "new", name, "an intent", *args)


def _output(kb: Path) -> dict[str, str]:
    root = kb / "output"
    return {
        p.relative_to(kb).as_posix(): p.read_text(encoding="utf-8")
        for p in root.rglob("*")
        if p.is_file()
    }


def _folders(kb: Path, kind: str) -> list[str]:
    return sorted(p.name for p in (kb / "output" / f"{kind}s").iterdir())


# ─── a failed run (#753) ─────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("mark", "error"),
    [
        (None, None),
        ("partial", ConnectionError("provider is down")),
        ("partial", RuntimeError("model error")),
        ("partial", KeyboardInterrupt()),
    ],
    ids=["writes nothing", "provider error", "runtime error", "ctrl-c"],
)
def test_failed_run_changes_nothing(kb: Path, kind: str, mark, error):
    assert _new(kb, kind, "first").exit_code == 0
    assert _new(kb, kind, "second", "-y").exit_code == 0
    before = _output(kb)

    result = _new(kb, kind, mark, "-y", error=error)

    assert result.exit_code != 0
    assert _output(kb) == before
    if not isinstance(error, KeyboardInterrupt):
        assert "[ERROR]" in result.output
        assert f"The current output/{kind}s/one/ is unchanged." in result.output


@pytest.mark.parametrize("kind", KINDS)
def test_failed_first_run_leaves_no_folder(kb: Path, kind: str):
    result = _new(kb, kind, "partial", error=ConnectionError("provider is down"))

    assert result.exit_code == 1
    assert "provider is down" in result.output
    assert _folders(kb, kind) == []
    assert _new(kb, kind, "first").exit_code == 0  # the name is still free


def test_rollback_after_a_failed_run_restores_the_version_before(kb: Path):
    _new(kb, "skill", "first")
    _new(kb, "skill", "second", "-y")
    _new(kb, "skill", None, "-y")

    assert _cli(kb, "skill", "rollback", "one", "-y").exit_code == 0

    assert _output(kb)[MAIN["skill"]] == _text("skill", "first")
    assert (
        _text("skill", "second") == _output(kb)["output/skills/one-workspace/iteration-2/SKILL.md"]
    )


def test_typing_mistake_in_the_skill_name_keeps_the_deck(kb: Path):
    _new(kb, "deck", "first")
    before = _output(kb)

    result = _new(kb, "deck", "second", "-y", "--skill", "openkb-deck-neonn")

    assert result.exit_code == 1
    assert "not installed" in result.output
    assert _output(kb) == before


def test_deck_that_fails_the_check_does_not_replace_the_current_one(kb: Path):
    _new(kb, "deck", "first")
    before = _output(kb)

    result = _new(kb, "deck", "x\"><img src='https://foreign.example/a.png'>", "-y")

    assert result.exit_code == 1
    assert "not self-contained" in result.output
    assert "output/decks/one-workspace/failed/" in result.output
    after = _output(kb)
    assert "foreign.example" in after.pop("output/decks/one-workspace/failed/index.html")
    assert after == before


@pytest.mark.parametrize("kind", KINDS)
def test_good_run_saves_the_current_version(kb: Path, kind: str):
    _new(kb, kind, "first")
    current = kb / MAIN[kind]
    current.write_text("edited by hand", encoding="utf-8")
    (current.parent / "references").mkdir()
    (current.parent / "references" / "old.md").write_text("old", encoding="utf-8")

    result = _new(kb, kind, "second", "-y")

    assert result.exit_code == 0, result.output
    assert f"one-workspace{os.sep}iteration-1" in result.output
    assert "second" in current.read_text(encoding="utf-8")
    assert not (current.parent / "references").exists()
    saved = current.parent.parent / "one-workspace" / "iteration-1"
    assert (saved / current.name).read_text(encoding="utf-8") == "edited by hand"
    assert (saved / "references" / "old.md").is_file()
    assert _folders(kb, kind) == ["one", "one-workspace"]


@pytest.mark.parametrize("kind", KINDS)
def test_linked_folder_is_refused_before_the_model_runs(kb: Path, kind: str, tmp_path: Path):
    outside = tmp_path / "mine"
    outside.mkdir()
    (outside / "a.txt").write_text("mine", encoding="utf-8")
    link = (kb / MAIN[kind]).parent
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)

    result = _new(kb, kind, None, "-y", error=AssertionError("the model was called"))

    assert result.exit_code == 1
    assert "is a link" in result.output
    assert (outside / "a.txt").read_text(encoding="utf-8") == "mine"


def test_error_in_the_swap_is_rolled_back(kb: Path):
    _new(kb, "skill", "first")
    before = _output(kb)
    rename = Path.rename

    def broken(self, target):
        if self.name == "draft":
            raise OSError("disk full")
        return rename(self, target)

    with new_draft(kb, "one", "skills", overwrite=True) as draft:
        (draft / "SKILL.md").write_text("new", encoding="utf-8")
        with patch.object(Path, "rename", broken), pytest.raises(OSError, match="disk full"):
            publish_draft(kb, "one", "skills", draft)

    assert _output(kb) == before


def _python(code: str, *args: object) -> subprocess.Popen:
    head = f"import sys; sys.path[:0] = {[str(Path(__file__).parent), *sys.path]!r}\n"
    env = {**os.environ, "LLM_API_KEY": "test-key"}
    return subprocess.Popen(
        [sys.executable, "-c", head + textwrap.dedent(code), *map(str, args)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@pytest.mark.parametrize("moment", ["run", "swap"])
def test_killed_process_leaves_the_current_version(kb: Path, moment: str):
    _new(kb, "skill", "first")
    before = _output(kb)
    killed = _python(
        """
        import os
        from pathlib import Path
        from openkb.skill.workspace import new_draft, publish_draft

        kb, moment = Path(sys.argv[1]), sys.argv[2]
        with new_draft(kb, "one", "skills", overwrite=True) as draft:
            (draft / "SKILL.md").write_text("new", encoding="utf-8")
            if moment == "run":
                os._exit(9)
            Path.rename = lambda self, target: os._exit(9)
            publish_draft(kb, "one", "skills", draft)
        """,
        kb,
        moment,
    )
    assert killed.wait(60) == 9
    if moment == "swap":
        assert MAIN["skill"] not in _output(kb)  # the old folder was already gone

    # The next process that takes the lock of the knowledge base repairs it.
    with kb_ingest_lock(kb / ".openkb"):
        pass
    assert (kb / MAIN["skill"]).read_text(encoding="utf-8") == before[MAIN["skill"]]
    _new(kb, "skill", None, "-y")  # and the next run removes the draft
    assert _output(kb) == before


# ─── two runs at once (#757) ─────────────────────────────────────────────────

_RUN = """
import time
from pathlib import Path
from unittest.mock import patch
from click.testing import CliRunner
from test_output_versions import _call, _text, _write_main
from openkb.cli import cli

kb, kind, mark, go = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])

async def run(agent, seed, **kwargs):
    if kind == "skill":
        await _call(agent, "write_skill_file", path=f"references/{mark}.md", content=mark)
    go.with_suffix(".started").touch()
    while not go.exists():
        time.sleep(0.05)
    await _write_main(agent, kind, _text(kind, mark))

with patch("agents.Runner.run", new=run):
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), kind, "new", "one", "i", "-y"])
print(result.output)
sys.exit(result.exit_code)
"""


@pytest.mark.parametrize("kind", KINDS)
def test_second_run_for_a_name_is_refused(kb: Path, kind: str, tmp_path: Path):
    _new(kb, kind, "old")
    go = tmp_path / "go"
    first = _python(_RUN, kb, kind, "first", go)
    try:
        for _ in range(600):
            if go.with_suffix(".started").exists() or first.poll() is not None:
                break
            time.sleep(0.05)
        assert go.with_suffix(".started").exists(), first.communicate()[0]

        second = _new(kb, kind, "second", "-y")
        assert second.exit_code == 1
        assert f"Another run is writing output/{kind}s/one/" in second.output
        assert _new(kb, kind, "other", name="two").exit_code == 0  # another name is free
        assert "old" in (kb / MAIN[kind]).read_text(encoding="utf-8")
    finally:
        go.touch()
        output = first.communicate(timeout=60)[0]

    assert first.returncode == 0, output
    current = (kb / MAIN[kind]).parent
    assert "first" in (kb / MAIN[kind]).read_text(encoding="utf-8")
    if kind == "skill":
        assert [p.name for p in (current / "references").iterdir()] == ["first.md"]


@pytest.mark.asyncio
async def test_two_runs_in_one_process(kb: Path):
    """The REST API and the chat run in one process: the rule holds there too."""

    def generator() -> Generator:
        return Generator(
            target_type="skill", name="one", intent="i", kb_dir=kb, model="m", overwrite=True
        )

    async def run(agent, seed, **kwargs):
        await asyncio.sleep(0.1)
        await _write_main(agent, "skill", _text("skill", "first"))

    with patch("agents.Runner.run", new=run):
        results = await asyncio.gather(generator().run(), generator().run(), return_exceptions=True)

    assert results[0] == kb / "output" / "skills" / "one"
    assert isinstance(results[1], OutputConflictError)


# ─── the REST API (#752) ─────────────────────────────────────────────────────


@pytest.fixture
def client(kb: Path, monkeypatch) -> TestClient:
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api._resolve_kb", lambda name: kb)
    return TestClient(create_app(), base_url="http://localhost")


def _post(client: TestClient, kind: str, **more):
    body = {"kb": "kb", "name": "one", "intent": "i", "stream": False, **more}
    return client.post(f"/api/v1/{kind}", json=body)


@pytest.mark.parametrize("kind", KINDS)
def test_api_refuses_an_existing_name(client: TestClient, kb: Path, kind: str):
    _new(kb, kind, "first")
    before = _output(kb)

    with _model(kind, "second"):
        answer = _post(client, kind)
        stream = _post(client, kind, stream=True)

    assert answer.status_code == 409
    assert f"output/{kind}s/one/ already exists" in answer.json()["detail"]
    assert "event: error" in stream.text and "already exists" in stream.text
    assert "event: final" not in stream.text
    assert _output(kb) == before


@pytest.mark.parametrize("kind", KINDS)
def test_api_overwrites_on_request_and_saves_the_old_version(
    client: TestClient, kb: Path, kind: str
):
    _new(kb, kind, "first")
    old = _output(kb)[MAIN[kind]]

    with _model(kind, "second"):
        assert _post(client, kind, overwrite=True).status_code == 200

    after = _output(kb)
    assert "second" in after[MAIN[kind]]
    saved = MAIN[kind].replace("one/", "one-workspace/iteration-1/")
    assert after[saved] == old


@pytest.mark.parametrize("kind", KINDS)
def test_api_reports_a_run_that_wrote_nothing(client: TestClient, kb: Path, kind: str):
    _new(kb, kind, "first")
    before = _output(kb)

    with _model(kind, None):
        answer = _post(client, kind, overwrite=True)

    assert answer.status_code == 500
    assert _output(kb) == before


# ─── the name of the workspace (#758) ────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_name_of_a_workspace_is_refused(client: TestClient, kb: Path, kind: str):
    _new(kb, kind, "first")
    _new(kb, kind, "second", "-y")
    before = _output(kb)

    result = _new(kb, kind, "third", "-y", name="one-workspace")
    with _model(kind, "third"):
        answer = _post(client, kind, name="one-workspace", overwrite=True)

    assert result.exit_code == 1
    assert "must not end in '-workspace'" in result.output
    assert answer.status_code == 400
    assert _output(kb) == before


@pytest.mark.parametrize("name", ["workspace", "one-workspaces", "workspace-one"])
def test_names_near_the_rule_are_fine(kb: Path, name: str):
    with _model("skill", "first"):
        assert _cli(kb, "skill", "new", name, "i").exit_code == 0
