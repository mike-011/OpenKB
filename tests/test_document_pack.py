"""The document pack, and the whole path from a batch of documents to a wiki.

``openkb add`` and the compiler run for real; only the model's replies are
faked, at ``litellm``. Tests of ``add`` stub the compiler and tests of the
compiler skip ``add``, so a break between the two shows only here (#465).
"""

from __future__ import annotations

import json
import os
import re
from unittest import mock

import pytest
from click.testing import CliRunner
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

from benchmarks.document_pack import CORE, load_pack, write_documents
from openkb.cli import cli, initialize_kb
from openkb.lint import check_index_sync, find_broken_links, find_orphans
from openkb.state import HashRegistry

PACK = load_pack()
LANGUAGES = [code for code in PACK if code != CORE]
DOCUMENTS = {name: text for part in PACK.values() for name, text in part["documents"].items()}
OWN_PAGE = {code: next(iter(PACK[code]["documents"])) for code in LANGUAGES}
CONCEPT = "access-rules"


def test_pack_has_the_languages_we_promise():
    assert {"en", "ru", "uk"} <= set(LANGUAGES)


@pytest.mark.parametrize("code", LANGUAGES)
def test_every_language_follows_the_template(code):
    part = PACK[code]
    assert len(part["documents"]) == 1
    assert [q["kind"] for q in part["questions"]] == ["fact", "cross-document", "unanswerable"]
    fact, cross, unanswerable = part["questions"]
    assert fact["document"] == OWN_PAGE[code]
    assert cross["document"] in PACK[CORE]["documents"]
    assert "document" not in unanswerable and "expect" not in unanswerable


@pytest.mark.parametrize("code", PACK)
def test_expected_facts_are_in_the_named_document(code):
    for question in PACK[code]["questions"]:
        for fact in question.get("expect", []):
            assert fact in DOCUMENTS[question["document"]], (question["q"], fact)


@pytest.mark.parametrize("code", LANGUAGES)
def test_own_facts_are_in_no_other_document(code):
    """Otherwise a model could answer from another language's page."""
    for fact in PACK[code]["questions"][0]["expect"]:
        assert [name for name, text in DOCUMENTS.items() if fact in text] == [OWN_PAGE[code]]


class FakeModel:
    """Answers each compiler prompt from the document it was given."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    @staticmethod
    def _text(message: dict) -> str:
        content = message["content"]
        return content if isinstance(content, str) else "".join(part["text"] for part in content)

    def _reply(self, messages: list[dict]) -> str:
        texts = [self._text(m) for m in messages]
        prompt = texts[-1]
        self.prompts.append(prompt)
        name = next(m[1] for t in texts if (m := re.search(r"^New document: (\S+)", t, re.M)))
        source = DOCUMENTS[name]
        # The link to a page that does not exist must never reach the wiki.
        body = f"{source}\nSee [[concepts/{CONCEPT}]] and [[concepts/invented-page]].\n"
        if prompt.startswith("New document:"):
            return json.dumps({"description": f"About {name}", "content": body})
        if prompt.startswith("Based on the summary above"):
            known = f"- {CONCEPT}" in prompt
            page = [{"name": CONCEPT, "title": "Access rules"}]
            none: dict = {"create": [], "update": [], "related": []}
            return json.dumps(
                {"concepts": none | {"update" if known else "create": page}, "entities": none}
            )
        if prompt.startswith(("Write the concept page", "Update the concept page")):
            content = f"Rules used by [[summaries/{name}]] and [[concepts/invented-page]]."
            return json.dumps({"description": "Who gets access", "content": content})
        if prompt.startswith("Task: Rewrite the summary"):
            return body
        raise AssertionError(f"the fake model does not know this prompt: {prompt[:80]!r}")

    def stream(self, *, messages, **_kwargs):
        delta = Delta(role="assistant", content=self._reply(messages))
        choice = StreamingChoices(index=0, delta=delta, finish_reason="stop")
        return [ModelResponseStream(id="fake", model="fake", choices=[choice])]

    async def astream(self, **kwargs):
        return self.stream(**kwargs)


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr("litellm.completion", fake.stream)
    monkeypatch.setattr("litellm.acompletion", fake.astream)
    return fake


@pytest.fixture
def run(tmp_path, monkeypatch, model):
    """A knowledge base with the whole pack added; returns the CLI runner."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "global")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", tmp_path / "global" / "global.yaml")
    initialize_kb(tmp_path / "kb", model="openai/fake", api_key="fake")
    write_documents(PACK, tmp_path / "inbox")

    def invoke(*args: str) -> str:
        result = CliRunner().invoke(cli, ["--kb-dir", str(tmp_path / "kb"), *args])
        assert result.exit_code == 0, result.output
        return result.output

    # `add` exports the API key to the process; do not leave it to other tests.
    with mock.patch.dict(os.environ):
        invoke("add", str(tmp_path / "inbox"))
        yield invoke


def _pages(wiki):
    return {
        str(p.relative_to(wiki)): p.read_text(encoding="utf-8")
        for p in wiki.rglob("*.md")
        if p.name not in ("log.md", "AGENTS.md")
    }


def _assert_sound(wiki):
    assert find_broken_links(wiki) == []
    assert check_index_sync(wiki) == []
    assert find_orphans(wiki) == []
    assert not [name for name, text in _pages(wiki).items() if "invented-page" in text]


def test_a_batch_of_documents_becomes_a_linked_wiki(tmp_path, run):
    wiki = tmp_path / "kb" / "wiki"
    pages = _pages(wiki)
    for part in PACK.values():
        for question in part["questions"]:
            for fact in question.get("expect", []):
                assert fact in pages[f"summaries/{question['document']}.md"]
    concept = pages[f"concepts/{CONCEPT}.md"]
    for name in DOCUMENTS:
        assert f"summaries/{name}" in pages["index.md"]
        assert f"summaries/{name}" in concept
    _assert_sound(wiki)
    entries = HashRegistry(tmp_path / "kb" / ".openkb" / "hashes.json").all_entries().values()
    assert {e["doc_name"] for e in entries} == set(DOCUMENTS)


def test_adding_the_same_batch_again_changes_nothing(tmp_path, run, model):
    wiki = tmp_path / "kb" / "wiki"
    before, asked = _pages(wiki), len(model.prompts)
    run("add", str(tmp_path / "inbox"))
    assert _pages(wiki) == before
    assert len(model.prompts) == asked


def test_removing_a_document_leaves_no_trace(tmp_path, run):
    wiki = tmp_path / "kb" / "wiki"
    gone = OWN_PAGE["uk"]
    run("remove", gone, "--yes")
    pages = _pages(wiki)
    assert not [name for name, text in pages.items() if gone in name or gone in text]
    assert len([name for name in pages if name.startswith("summaries/")]) == len(DOCUMENTS) - 1
    _assert_sound(wiki)
