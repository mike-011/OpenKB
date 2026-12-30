"""A document that does not fit ``context_length`` is refused when it is added (#708)."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import litellm
import pymupdf
import pytest
import yaml
from agents import Runner
from click.testing import CliRunner
from fastapi.testclient import TestClient
from prompt_toolkit.styles import Style

from openkb import context_length as cl
from openkb.add_failure import error_text, forget_failure, too_long_text
from openkb.agent import compiler
from openkb.agent.chat import _run_add
from openkb.agent.linter import build_lint_agent
from openkb.agent.query import build_query_agent, build_run_config_from_bundle
from openkb.api import create_app
from openkb.cli import add_single_file, cli, iter_recompile
from openkb.config import LlmCredentialBundle, resolve_credential_bundle
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import S3Binding
from openkb.connectors.state import read_state
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import _sync_one
from openkb.indexer import IndexResult, index_long_document
from openkb.skill.creator import build_skill_create_agent
from openkb.skill.evaluator import generate_eval_set, grade_coverage, grade_one
from openkb.state import HashRegistry

MODEL = "ollama_chat/some-local-model"
LENGTH = 65536
ROOM = "at most 55854 fit into context_length 65536 in config.yaml"
LONG = "word " * 70_000
SHORT = "A short note about pears."


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    yield
    forget_failure()
    cl.set_context_length(None)
    cl.watch_requests(None)
    if cl._size_logger in litellm.callbacks:
        litellm.callbacks.remove(cl._size_logger)


@pytest.fixture
def kb(kb_dir):
    _configure(kb_dir, context_length=LENGTH)
    return kb_dir


@pytest.fixture
def model():
    """Stands in for the model; ``model.called`` tells whether anything was sent."""

    def answer(model, messages, **kwargs):
        text = '{"description": "d", "content": "c", "concepts": {}, "entities": {}}'
        usage = litellm.Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2)
        return [litellm.ModelResponse(choices=[{"message": {"content": text}}], usage=usage)]

    with patch("litellm.completion", side_effect=answer) as send:
        yield send


def _configure(kb_dir: Path, **config) -> None:
    path = kb_dir / ".openkb" / "config.yaml"
    path.write_text(yaml.safe_dump({"model": MODEL, **config}))


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    return path


def _pdf(path: Path, pages: int, words: int) -> Path:
    path.parent.mkdir(exist_ok=True)
    with pymupdf.open() as doc:
        for number in range(pages):
            page = doc.new_page(width=2000, height=4000)
            text = f"Page {number} " + "word " * words
            assert page.insert_textbox((10, 10, 1990, 3990), text, fontsize=8) > 0
        doc.save(path)
    return path


def _wiki(kb_dir: Path) -> dict[str, str]:
    files = [*(kb_dir / "wiki").rglob("*.md"), *(kb_dir / "raw").rglob("*")]
    return {str(p): p.read_bytes().hex() for p in files if p.is_file()}


def test_the_command_line_refuses_one_file(kb, model, tmp_path_factory):
    source = _write(tmp_path_factory.mktemp("in") / "big.md", LONG)
    before = _wiki(kb)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "add", str(source)])
    assert result.exit_code == 0, result.output
    assert "[SKIP] Not processed: big.md: it needs about 71" in result.output
    assert ROOM in result.output
    assert "rough estimate" in result.output
    model.assert_not_called()
    assert _wiki(kb) == before
    assert HashRegistry(kb / ".openkb" / "hashes.json").all_entries() == {}
    assert not list((kb / ".openkb" / "staging").glob("*"))


def test_a_folder_lists_every_refused_file_and_adds_the_others(kb, model, tmp_path_factory):
    folder = tmp_path_factory.mktemp("in")
    for name, text in {"a.md": LONG, "b.md": SHORT, "c.md": LONG, "empty.md": ""}.items():
        _write(folder / name, text)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "add", str(folder)])
    assert result.exit_code == 0, result.output
    assert "Added: 1, Skipped: 3, Failed: 0" in result.output
    empty, listed = result.output.split("Empty files, not processed (1):")[1].split(
        "Too long for the model, not processed (2):"
    )
    assert empty.split() == ["-", str(folder / "empty.md")]
    assert f"- {folder / 'a.md'}: it needs about" in listed
    assert f"- {folder / 'c.md'}: it needs about" in listed
    assert listed.count(ROOM) == 2


@pytest.mark.parametrize("stream", ["false", "true"])
def test_a_rest_upload_says_why_and_keeps_no_copy(kb, model, monkeypatch, stream):
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: kb)
    response = TestClient(create_app(), base_url="http://localhost").post(
        "/api/v1/add",
        data={"kb": "kb", "stream": stream},
        files=[
            ("files", ("big.md", LONG.encode(), "text/markdown")),
            ("files", ("small.md", SHORT.encode(), "text/markdown")),
        ],
    )
    assert response.status_code == 200
    if stream == "true":
        frames = [f for f in response.text.split("\n\n") if f.startswith("event: final")]
        body = json.loads(frames[0].split("data: ", 1)[1])
    else:
        body = response.json()
    big, small = body["files"]
    assert (big["status"], big["saved_path"]) == ("skipped", None)
    assert big["message"].startswith("Not processed: big.md: it needs about 71")
    assert ROOM in big["message"]
    assert str(kb) not in big["message"]
    assert big["reason_code"] == "document_too_long"
    assert big["reason_details"].pop("size") // 1000 == 71
    assert big["reason_details"] == {"limit": 55854, "context_length": LENGTH}
    assert "reason_code" not in small and "reason_details" not in small
    assert (small["status"], small["message"]) == ("added", "Added: small.md")
    assert body["skipped_count"] == 1
    assert not (kb / "raw" / "big.md").exists()


@pytest.mark.asyncio
async def test_a_folder_in_the_chat_has_the_same_list(kb, model, tmp_path_factory, capsys):
    """The chat runs each add in another thread."""
    folder = tmp_path_factory.mktemp("in")
    for name, text in {"a.md": LONG, "empty.md": ""}.items():
        _write(folder / name, text)
    with patch("openkb.agent.chat._fmt", lambda style, *parts: print(*(t for _, t in parts))):
        await _run_add(str(folder), kb, Style([]))
    output = capsys.readouterr().out
    assert "Empty files, not processed (1):" in output
    listed = output.split("Too long for the model, not processed (1):")[1]
    assert f"- {folder / 'a.md'}: it needs about 71" in listed
    model.assert_not_called()


def test_a_chat_over_rest_names_the_option():
    """The fixed texts of the API keep the advice of our own refusal."""
    error = cl._too_long(9, 8192, 2048, MODEL, "ask a narrower question")
    text = error_text("Chat", error)
    assert text.startswith("Chat failed: it needs about 9 tokens")
    assert text.endswith("ask a narrower question") and "context_length 8192" in text


class _Bucket:
    def __init__(self, version: str, text: str) -> None:
        self.version, self.text, self.downloads = version, text, 0

    def list_objects(self):
        return [RemoteObject(identity="s3://b/big.md", name="big.md", version=self.version)]

    def download(self, obj, dest: Path) -> None:
        self.downloads += 1
        dest.write_text(self.text)


def test_a_sync_names_the_file_and_tries_again_after_the_limit_is_raised(kb, model):
    binding = S3Binding(name="docs", bucket="b", region="r", prefix="")
    upsert_binding(kb, binding)
    removed = []

    def sync(bucket):
        def add(path, kb_dir, identity):
            return add_single_file(path, kb_dir, identity=identity)

        return _sync_one(
            kb, binding, bucket, add, lambda kb_dir, name: removed.append(name) or "removed"
        )

    assert sync(_Bucket("1", SHORT)).added == 1
    bucket = _Bucket("2", LONG)
    report = sync(bucket)
    assert (report.ok, report.skipped, report.updated) == (True, 1, 0)
    (item,) = report.not_processed
    assert (item.name, item.reason_code, report.error) == ("big.md", "document_too_long", None)
    assert item.message.startswith("Not processed: big.md: it needs about 71")
    assert ROOM in item.message and item.reason_details["limit"] == 55854
    assert read_state(kb)["docs"]["versions"] == {"s3://b/big.md": ""}
    assert SHORT in (kb / "wiki" / "sources" / "big.md").read_text()
    _configure(kb, context_length=200_000)
    report = sync(bucket)
    assert (report.updated, report.not_processed, bucket.downloads) == (1, [], 2)
    assert removed == []


def test_the_instructions_the_answer_and_a_margin_count_too(kb, model):
    """The words alone would fit into 65536, and with the answer they do not."""
    document = _write(kb / "in" / "edge.md", "word " * 57_000)
    assert add_single_file(document, kb) == "skipped"
    _write(document, "word " * 53_000)
    assert add_single_file(document, kb) == "added"


@pytest.mark.parametrize("config", [{}, {"context_length": None}, {"context_length": "64k"}])
def test_without_the_option_nothing_is_refused(kb, model, config, caplog):
    _configure(kb, **config)
    assert add_single_file(_write(kb / "in" / "big.md", LONG), kb) == "added"
    assert model.called
    assert too_long_text() is None
    pdf = _pdf(kb / "in" / "long.pdf", 21, 4000)
    with patch("openkb.indexer.index_long_document", side_effect=RuntimeError("reached")) as index:
        assert add_single_file(pdf, kb) == "failed"
    index.assert_called_once()
    assert cl._size_logger not in litellm.callbacks


def test_recompile_leaves_the_pages_of_a_document_that_no_longer_fits(kb, model):
    _configure(kb)
    assert add_single_file(_write(kb / "in" / "big.md", LONG), kb) == "added"
    model.reset_mock()
    _configure(kb, context_length=LENGTH)
    before = _wiki(kb)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "recompile", "big"])
    assert "[ERROR] Compilation failed: Not processed: big: it needs about" in result.output
    assert ROOM in result.output

    async def rest():
        bundle = resolve_credential_bundle(kb)
        return [event async for event in iter_recompile(kb, "big", bundle=bundle)]

    doc = next(event for event in asyncio.run(rest()) if event["event"] == "doc")
    assert doc["status"] == "error"
    assert "Compilation failed: it needs about 71" in doc["message"] and ROOM in doc["message"]
    assert str(kb) not in doc["message"]
    model.assert_not_called()
    after = _wiki(kb)
    before.pop(str(kb / "wiki" / "log.md")), after.pop(str(kb / "wiki" / "log.md"))
    assert after == before


def test_an_incomplete_document_that_no_longer_fits_is_not_retried(kb, model):
    _configure(kb)
    document = _write(kb / "in" / "big.md", LONG)
    assert add_single_file(document, kb) == "added"
    registry = HashRegistry(kb / ".openkb" / "hashes.json")
    file_hash, meta = next(iter(registry.all_entries().items()))
    registry.add(file_hash, {**meta, "status": "partial"})
    model.reset_mock()
    _configure(kb, context_length=LENGTH)
    assert add_single_file(document, kb) == "skipped"
    assert ROOM in (too_long_text() or "")
    model.assert_not_called()


def test_a_long_pdf_counts_by_its_pieces_and_not_as_a_whole(kb):
    """84,000 words do not fit at once, but PageIndex sends about 44,000 at most."""
    pdf = _pdf(kb / "in" / "long.pdf", 21, 4000)
    with patch("openkb.indexer.index_long_document", side_effect=RuntimeError("reached")) as index:
        assert add_single_file(pdf, kb) == "failed"
        index.assert_called_once()
        _configure(kb, context_length=32768)
        assert add_single_file(pdf, kb) == "skipped"
        index.assert_called_once()
    assert "it needs about 44" in (too_long_text() or "")


def test_a_long_pdf_in_the_cloud_is_not_limited(kb, monkeypatch):
    monkeypatch.setenv("PAGEINDEX_API_KEY", "k")
    _configure(kb, context_length=8192)
    pdf = _pdf(kb / "in" / "long.pdf", 21, 4000)
    with patch("openkb.indexer.index_long_document", side_effect=RuntimeError("reached")) as index:
        assert add_single_file(pdf, kb) == "failed"
    index.assert_called_once()


@pytest.fixture
def server(monkeypatch):
    """An Ollama server that records every request it gets."""
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/chat":
                received.append(body)
            prompt = json.dumps(body.get("messages", ""))
            if "hierarchical tree structure" in prompt:
                chapters = [("1", "T", 1), ("2", "U", 20)]
                answer = json.dumps(
                    [
                        {"structure": s, "title": t, "physical_index": f"<physical_index_{p}>"}
                        for s, t, p in chapters
                    ]
                )
            elif "designing an evaluation set" in prompt:
                answer = '{"should_trigger": ["a"], "should_not": ["b"]}'
            else:
                answer = json.dumps(
                    {"answer": "yes", "start_begin": "yes", "toc_detected": "no", "content": "c"}
                )
            message = {"role": "assistant", "content": answer}
            data = json.dumps({"model": "m", "message": message, "done": True}).encode() + b"\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_API_BASE", f"http://127.0.0.1:{http.server_port}")
    monkeypatch.setattr(litellm, "drop_params", True)  # as ollama_adapter does
    yield received
    http.shutdown()
    http.server_close()


def _requests(received: list[dict]) -> list[str]:
    """Everything that was sent since the last call, except the texts."""
    sent = sorted(
        json.dumps({k: v for k, v in body.items() if k != "messages"}, sort_keys=True)
        for body in received
    )
    assert sent
    received.clear()
    return sent


def _compile(kb_dir, bundle):
    source = _write(kb_dir / "wiki" / "sources" / "note.md", SHORT)
    asyncio.run(compiler.compile_short_doc("note", source, kb_dir, MODEL, bundle=bundle))


def _compile_page(kb_dir, bundle):
    messages = [{"role": "user", "content": "hello"}]
    asyncio.run(compiler._llm_call_async(MODEL, messages, "concept", bundle=bundle))


def _compile_long(kb_dir, bundle):
    page = _write(kb_dir / "wiki" / "summaries" / "long.md", SHORT)
    asyncio.run(compiler.compile_long_doc("long", page, "id", kb_dir, MODEL, bundle=bundle))


def _index(kb_dir, bundle):
    pdf = _pdf(kb_dir / "raw" / "long.pdf", 21, 10)
    cl.watch_requests(bundle.context_length)
    index_long_document(pdf, kb_dir)


def _agent(build):
    def run(kb_dir, bundle):
        agent = build(kb_dir, bundle)
        config = build_run_config_from_bundle(MODEL, bundle)
        asyncio.run(Runner.run(agent, "hello", run_config=config))

    return run


def _evaluate(kb_dir, bundle):
    cl.set_context_length(bundle.context_length)
    skill = kb_dir / "skill"
    _write(skill / "SKILL.md", "---\nname: s\ndescription: d\n---\nBody")
    asyncio.run(generate_eval_set(skill, model=MODEL, count=1))
    asyncio.run(grade_one("d", "q", model=MODEL))
    asyncio.run(grade_coverage("d", "q", model=MODEL))


CALLERS = {
    "short document": _compile,
    "concept page": _compile_page,
    "long document": _compile_long,
    "PageIndex": _index,
    "query and chat": _agent(lambda kb, b: build_query_agent(str(kb / "wiki"), MODEL, bundle=b)),
    "lint": _agent(lambda kb, b: build_lint_agent(str(kb / "wiki"), MODEL, bundle=b)),
    "skill": _agent(
        lambda kb, b: build_skill_create_agent(
            wiki_root=str(kb / "wiki"),
            skill_root=str(kb / "output" / "skills" / "s"),
            skill_name="s",
            intent="i",
            model=MODEL,
            bundle=b,
        )
    ),
    "skill evaluation": _evaluate,
}


@pytest.mark.parametrize("caller", CALLERS)
def test_the_option_changes_nothing_in_the_requests_of(caller, kb_dir, server):
    """The same requests with and without it: no num_ctx, max_tokens or any other key."""
    sent = {}
    for length in (None, 65432):
        _configure(kb_dir, **({"context_length": length} if length else {}))
        bundle = LlmCredentialBundle(context_length=length)
        CALLERS[caller](kb_dir, bundle)
        assert not any("65432" in json.dumps(body) for body in server)
        sent[length] = _requests(server)
    assert sent[None] == sent[65432]
    assert "num_ctx" not in "".join(sent[65432])


def test_a_request_of_pageindex_that_was_cut_refuses_the_pdf(kb, server):
    """PageIndex can send a chapter as a whole; this is seen only while it works."""
    pdf = _pdf(kb / "in" / "long.pdf", 21, 4000)
    before = _wiki(kb)

    def index(path, kb_dir, doc_name):
        messages = [{"role": "user", "content": LONG}]
        asyncio.run(litellm.acompletion(model=MODEL, messages=messages))
        page = _write(kb_dir / "wiki" / "summaries" / f"{doc_name}.md", SHORT)
        return IndexResult(doc_id="id", description="", tree={"page": str(page)})

    with patch("openkb.indexer.index_long_document", side_effect=index):
        assert add_single_file(pdf, kb) == "skipped"
    assert len(server) == 1
    assert "it needs about 7" in (too_long_text() or "")
    assert "context_length 65536 in config.yaml" in (too_long_text() or "")
    assert _wiki(kb) == before
    assert HashRegistry(kb / ".openkb" / "hashes.json").all_entries() == {}
