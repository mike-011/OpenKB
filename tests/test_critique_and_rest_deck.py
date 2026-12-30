"""``/critique`` on a deck, and what REST says about a bad deck (#796)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from agents.tool_context import ToolContext
from fastapi.testclient import TestClient
from prompt_toolkit.styles import Style

from openkb.agent.chat import _handle_slash_critique
from openkb.api import create_app
from openkb.deck.external_refs import with_network_policy
from openkb.skill.workspace import new_draft

KINDS = ("cover", "thesis", "quote", "data", "thesis", "compare", "chapter", "closing")
FOREIGN = "<img src='https://foreign.example/a.png'>"


def _deck(mark: str, kinds=KINDS, end: str = "</body></html>") -> str:
    slides = "".join(f'<section class="slide" data-type="{k}">{mark}</section>' for k in kinds)
    return f"<!doctype html><html><body>{slides}{end}"


@pytest.fixture
def kb(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: openai/gpt-4o\n", encoding="utf-8")
    (tmp_path / "wiki" / "concepts").mkdir(parents=True)
    (tmp_path / "wiki" / "concepts" / "a.md").write_text("# A\n", encoding="utf-8")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api._resolve_kb", lambda name: tmp_path)
    return tmp_path


def _model(text: str | None, error: Exception | None = None):
    """The model writes ``text`` to the only file it may write, and may then fail."""

    async def run(agent, seed, **kwargs):
        if text is not None:
            tool = next(t for t in agent.tools if t.name == "write_file")

            async def call(path: str) -> str:
                arguments = json.dumps({"path": path, "content": text})
                context = ToolContext(
                    None, tool_name="write_file", tool_call_id="1", tool_arguments=arguments
                )
                return str(await tool.on_invoke_tool(context, arguments))

            answer = await call("output/no.html")
            if answer.startswith("Access denied"):
                answer = await call(answer.rsplit(" ", 1)[1].rstrip("."))
            assert answer.startswith("Written:"), answer
        if error is not None:
            raise error

    return patch("agents.Runner.run", new=run)


def _files(kb: Path) -> dict[str, str]:
    root = kb / "output"
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in root.rglob("*")
        if p.is_file()
    }


def _put(kb: Path, text: str, path: str = "decks/one/index.html") -> None:
    file = kb / "output" / path
    file.parent.mkdir(parents=True)
    file.write_text(text, encoding="utf-8")


async def _critique(kb: Path, capsys, text, error=None, path="output/decks/one/index.html") -> str:
    with _model(text, error):
        await _handle_slash_critique(path, kb, Style([]))
    return capsys.readouterr().out


# ─── /critique ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("<html><body>cut off", None),
        (_deck("new", end=""), None),
        (_deck("new", kinds=KINDS[:5]), None),
        (_deck(f"new {FOREIGN}"), None),
        (_deck(""), None),
        (_deck("new").replace(' data-type="cover"', ""), None),
        (_deck("new", kinds=("thesis", *KINDS[1:])), None),
        (_deck("new", kinds=KINDS[:2]), RuntimeError("stopped")),
        (None, ConnectionError("down")),
    ],
    ids=[
        "cut off early",
        "no end",
        "fewer slides",
        "foreign picture",
        "empty slides",
        "kind lost",
        "no cover",
        "stopped",
        "provider",
    ],
)
async def test_bad_critique_leaves_the_deck(kb: Path, capsys, text, error):
    _put(kb, with_network_policy(_deck("old")))
    before = _files(kb)

    output = await _critique(kb, capsys, text, error)

    assert "[ERROR] The critic changed nothing" in output
    assert _files(kb) == before


@pytest.mark.asyncio
async def test_good_critique_saves_the_old_deck_and_keeps_the_policy(kb: Path, capsys):
    old = with_network_policy(_deck("old"))
    _put(kb, old)

    output = await _critique(kb, capsys, _deck("new"))

    assert "Previous version:" in output
    assert _files(kb) == {
        "decks/one/index.html": with_network_policy(_deck("new")),
        "decks/one-workspace/iteration-1/index.html": old,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("inside", [True, False])
async def test_critique_does_not_change_a_deck_behind_a_link(
    kb: Path, capsys, tmp_path_factory, inside: bool
):
    """No version of it can be saved, so it is refused as for ``deck new`` (#877)."""
    folder = kb / "output" / "shared" if inside else tmp_path_factory.mktemp("elsewhere")
    folder.mkdir(parents=True, exist_ok=True)
    elsewhere = folder / "index.html"
    elsewhere.write_text(_deck("old"), encoding="utf-8")
    (kb / "output" / "decks").mkdir(parents=True)
    (kb / "output" / "decks" / "one").symlink_to(elsewhere.parent)

    output = await _critique(kb, capsys, _deck("new"))

    assert "[ERROR]" in output and "link" in output
    assert elsewhere.read_text(encoding="utf-8") == _deck("old")


@pytest.mark.asyncio
async def test_critique_takes_a_path_through_a_link_as_the_system_does(
    kb: Path, capsys, tmp_path_factory
):
    """``one/../two`` is next to the target of the link ``one``, not the own deck ``two``."""
    _put(kb, _deck("mine"), "decks/two/index.html")
    (kb / "output/decks/one").symlink_to(tmp_path_factory.mktemp("elsewhere"))
    before = _files(kb)

    assert "[ERROR]" in await _critique(
        kb, capsys, _deck("new"), path="output/decks/one/../two/index.html"
    )
    assert _files(kb) == before


@pytest.mark.asyncio
async def test_critique_without_a_change_saves_nothing(kb: Path, capsys):
    _put(kb, with_network_policy(_deck("old")))
    before = _files(kb)

    assert "nothing to change" in await _critique(kb, capsys, None)
    assert _files(kb) == before


@pytest.mark.asyncio
async def test_critique_waits_for_no_other_run(kb: Path, capsys):
    _put(kb, _deck("old"))

    with new_draft(kb, "one", "decks", overwrite=True):
        output = await _critique(kb, capsys, _deck("new"))

    assert "Another run is writing" in output
    assert "old" in _files(kb)["decks/one/index.html"]


@pytest.mark.asyncio
async def test_critique_without_the_critic_is_an_error(kb: Path, capsys):
    _put(kb, _deck("old"))
    before = _files(kb)

    with patch("openkb.agent.skill_runner.scan_local_skills", return_value=[]):
        output = await _critique(kb, capsys, _deck("new"))

    assert "[ERROR]" in output and "not found" in output
    assert _files(kb) == before


@pytest.mark.asyncio
async def test_critique_of_another_html_file_works_as_before(kb: Path, capsys):
    _put(kb, "<p>old</p>", path="page.html")

    output = await _critique(kb, capsys, "<p>new</p>", path="output/page.html")

    assert "Critique pass complete" in output
    assert _files(kb)["page.html"] == "<p>new</p>"


# ─── REST ────────────────────────────────────────────────────────────────────


def _post(kb: Path, text: str | None, stream: bool, kind: str = "deck", **more):
    client = TestClient(create_app(), base_url="http://localhost")
    body = {"kb": "kb", "name": "one", "intent": "i", "stream": stream, **more}
    with _model(text):
        return client.post(f"/api/v1/{kind}", json=body)


def _error(answer) -> dict:
    """The data of the ``error`` event of a stream."""
    assert "event: final" not in answer.text
    lines = answer.text.splitlines()
    return json.loads(lines[lines.index("event: error") + 1].removeprefix("data: "))


@pytest.mark.parametrize("old", [None, "old"], ids=["first deck", "new version"])
def test_bad_deck_is_an_error_with_the_reason(kb: Path, old: str | None):
    if old:
        _put(kb, _deck(old))
    bad = _deck(f"new {FOREIGN}")

    error = _error(_post(kb, bad, stream=True, overwrite=True))
    answer = _post(kb, bad, stream=False, overwrite=True)

    place = "output/decks/one-workspace/failed/" if old else "output/decks/one/"
    assert error["code"] == 500 and error["reason_code"] == "check_failed"
    for text in (error["message"], answer.json()["detail"]):
        assert "https://foreign.example/a.png" in text
        assert str(kb) not in text
    assert place in error["message"]
    assert answer.status_code == 500


def test_good_deck_is_done(kb: Path):
    assert _post(kb, _deck("new"), stream=False).json()["status"] == "done"


@pytest.mark.parametrize("kind", ["deck", "skill"])
def test_reason_of_a_refusal(kb: Path, kind: str):
    _put(kb, _deck("old"), path=f"{kind}s/one/index.html")

    assert _error(_post(kb, None, True, kind))["reason_code"] == "exists"
    with new_draft(kb, "one", f"{kind}s", overwrite=True):
        assert _error(_post(kb, None, True, kind, overwrite=True))["reason_code"] == "in_use"


@pytest.mark.parametrize("kind", ["deck", "skill"])
def test_reason_for_a_linked_folder(kb: Path, kind: str):
    _put(kb, _deck("old"), path="elsewhere/index.html")
    (kb / "output" / f"{kind}s").mkdir()
    (kb / "output" / f"{kind}s" / "one").symlink_to(kb / "output" / "elsewhere")

    error = _error(_post(kb, None, True, kind, overwrite=True))

    assert (error["code"], error["reason_code"]) == (409, "link")
    assert "Replace the link by a folder" in error["message"]


@pytest.mark.asyncio
async def test_a_deck_without_slide_kinds_needs_none(kb: Path, capsys):
    plain = re.sub(' data-type="[a-z]+"', "", _deck("old"))
    _put(kb, plain)

    output = await _critique(kb, capsys, plain.replace("old", "new"))

    assert "Previous version:" in output


def test_other_errors_stay_in_the_log(kb: Path):
    error = _error(_post(kb, None, stream=True))

    assert "see server logs" in error["message"]
    assert "reason_code" not in error
