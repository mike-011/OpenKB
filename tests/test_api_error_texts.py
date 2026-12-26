"""No answer of the REST API holds a path of the server or a raw error (#689)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openkb.add_coordinator import DirtyRollbackError
from openkb.api import create_app
from openkb.state import HashRegistry

RAW = "provider says: sk-test-0000000000000000"


@pytest.fixture
def client(monkeypatch, kb_dir):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-0000000000000000")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda _kb: kb_dir)
    return TestClient(create_app(), base_url="http://localhost", raise_server_exceptions=False)


def _clean(text: str, kb_dir) -> None:
    assert str(kb_dir) not in text
    assert str(kb_dir.parent) not in text
    assert "provider says" not in text


def _events(text: str) -> dict[str, dict]:
    events = {}
    for block in text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        events[name.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))
    return events


def _add(client, stream: str):
    return client.post(
        "/api/v1/add",
        data={"kb": "kb", "stream": stream},
        files={"files": ("notes.md", b"# Notes\n\nText.\n", "text/markdown")},
    )


def _failing(exc: BaseException):
    def fail(*args, **kwargs):
        raise exc

    return fail


def _failing_async(exc: BaseException):
    async def fail(*args, **kwargs):
        raise exc

    return fail


def _failing_stream(exc: BaseException):
    async def fail(*args, **kwargs):
        raise exc
        yield

    return fail


@pytest.mark.parametrize("stream", ["true", "false"])
def test_add_that_ends_in_a_rollback_error(monkeypatch, client, kb_dir, caplog, stream):
    journal = kb_dir / ".openkb" / "journal" / "add.json"
    monkeypatch.setattr("openkb.cli.add_single_file", _failing(DirtyRollbackError("add", journal)))

    response = _add(client, stream)

    _clean(response.text, kb_dir)
    if stream == "true":
        assert _events(response.text)["error"]["message"] == "Add failed: see server logs"
        assert str(journal) in caplog.text
    else:
        assert response.status_code == 500


@pytest.mark.parametrize("stream", ["true", "false"])
@pytest.mark.parametrize("status", ["added", "failed"])
def test_normal_upload_has_relative_paths(monkeypatch, client, kb_dir, stream, status):
    monkeypatch.setattr("openkb.cli.add_single_file", lambda *a, **k: status)

    response = _add(client, stream)

    _clean(response.text, kb_dir)
    if stream == "true":
        events = _events(response.text)
        assert events["uploaded"]["saved_path"] == "raw/notes.md"
        assert events["file_start"]["saved_path"] == "raw/notes.md"
        item = events["file_done"]
    else:
        item = response.json()["files"][0]
    assert item["saved_path"] == ("raw/notes.md" if status == "added" else None)


def test_upload_that_cannot_be_saved(monkeypatch, client, kb_dir):
    real_open = Path.open
    target = kb_dir / "raw" / "notes.md"

    def refuse(path, mode="r", *args, **kwargs):
        if path == target and "w" in mode:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse)

    response = _add(client, "false")

    assert response.status_code == 500
    assert response.json()["detail"].startswith("Upload save failed: ")
    _clean(response.text, kb_dir)


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize(
    ("url", "body", "target", "fake"),
    [
        ("query", {"question": "q"}, "openkb.api.run_query", _failing_async),
        ("query", {"question": "q"}, "openkb.api_helpers.iter_agent_response_events", None),
        ("chat", {"message": "m"}, "openkb.api_helpers.iter_chat_turn_events", None),
    ],
)
def test_query_and_chat_errors(monkeypatch, client, kb_dir, url, body, target, fake, stream):
    if (fake is None) != stream and url == "query":
        pytest.skip("the other branch of the endpoint")
    exc = RuntimeError(f"{RAW} at {kb_dir}")
    monkeypatch.setattr("openkb.api_helpers.build_query_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.api_helpers.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.api.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr(target, (fake or _failing_stream)(exc))
    if url == "chat" and not stream:
        monkeypatch.setattr("openkb.api.iter_chat_turn_events", _failing_stream(exc))

    response = client.post(f"/api/v1/{url}", json={"kb": "kb", "stream": stream, **body})

    assert f"{url.title()} failed: see server logs" in response.text
    _clean(response.text, kb_dir)


def test_saved_answer_path_is_relative(monkeypatch, client, kb_dir):
    async def answer(*args, **kwargs):
        return "An answer."

    monkeypatch.setattr("openkb.api.run_query", answer)

    response = client.post(
        "/api/v1/query", json={"kb": "kb", "question": "q", "save": True, "stream": False}
    )

    assert response.json()["saved_path"].startswith("wiki/explorations/")


def _register(kb_dir, **meta) -> None:
    (kb_dir / "wiki" / "sources" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
        "a" * 64, {"name": "notes.md", "doc_name": "notes", "type": "md", **meta}
    )


@pytest.mark.parametrize("stream", [True, False])
def test_recompile_error_of_a_document(monkeypatch, client, kb_dir, stream):
    _register(kb_dir)
    monkeypatch.setattr(
        "openkb.agent.compiler.compile_short_doc",
        _failing_async(RuntimeError(f"{RAW} at {kb_dir}")),
    )

    response = client.post(
        "/api/v1/recompile", json={"kb": "kb", "doc_name": "notes", "stream": stream}
    )

    assert "Compilation failed: see server logs" in response.text
    _clean(response.text, kb_dir)


@pytest.mark.parametrize("stream", [True, False])
def test_partial_remove(monkeypatch, client, kb_dir, stream):
    _register(kb_dir, type="long_pdf", doc_id="doc-1")
    (kb_dir / ".openkb" / "pageindex.db").touch()
    monkeypatch.setattr(
        "openkb.cli._cleanup_pageindex", _failing(RuntimeError(f"{RAW} at {kb_dir}"))
    )

    response = client.post(
        "/api/v1/remove", json={"kb": "kb", "identifier": "notes.md", "stream": stream}
    )

    assert '"partial"' in response.text
    assert "see server logs" in response.text
    _clean(response.text, kb_dir)


def test_lint_answer(monkeypatch, client, kb_dir):
    _register(kb_dir)
    monkeypatch.setattr(
        "openkb.agent.linter.run_knowledge_lint",
        _failing_async(RuntimeError(f"{RAW} at {kb_dir}")),
    )

    response = client.post("/api/v1/lint", json={"kb": "kb"})

    body = response.json()
    assert body["knowledge_report"] == "Knowledge lint failed: see server logs"
    assert body["report_path"].startswith("wiki/reports/lint_")


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("kind", ["deck", "skill"])
def test_generator_errors_and_paths(monkeypatch, client, kb_dir, kind, stream):
    (kb_dir / "wiki" / "concepts" / "one.md").write_text("# One\n", encoding="utf-8")
    body = {"kb": "kb", "name": "a-name", "intent": "i", "stream": stream}
    run = "openkb.skill.generator.Generator.run"

    monkeypatch.setattr(run, _failing_async(RuntimeError(f"{RAW} at {kb_dir}")))
    failed = client.post(f"/api/v1/{kind}", json=body)
    assert f"{kind.title()} generation failed: see server logs" in failed.text
    _clean(failed.text, kb_dir)

    async def done(self):
        return None

    monkeypatch.setattr(run, done)
    made = client.post(f"/api/v1/{kind}", json=body)
    assert '"output/' in made.text
    _clean(made.text, kb_dir)
