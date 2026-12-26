"""A failed add says why in the API answer (#665)."""

from __future__ import annotations

import errno
import json

import litellm
import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import _add_for_api
from openkb.state import HashRegistry

# What a provider puts into an exception; none of it may reach the user.
SECRET = "sk-test-0000000000000000"
SERVER_PATH = "/data/openkb-kbs/alpha/.openkb/config.yaml"
RAW = f"provider says: Authorization: Bearer {SECRET} while reading {SERVER_PATH}"


def _raising(exc: BaseException):
    async def compile_short_doc(*args, **kwargs):
        raise exc

    return compile_short_doc


def _upload(kb_dir, name: str = "notes.md"):
    path = kb_dir / "raw" / name
    path.write_text("# Notes\n\nRemus Lupin keeps the minutes.\n", encoding="utf-8")
    return path


def _assert_safe(result, kb_dir) -> None:
    for leak in (SECRET, SERVER_PATH, str(kb_dir), "Traceback", "provider says"):
        assert leak not in result.message


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr("openkb.cli.time.sleep", lambda _seconds: None)


@pytest.mark.parametrize(
    ("error", "code", "words"),
    [
        (litellm.AuthenticationError, "model_key", "refused the API key"),
        (litellm.NotFoundError, "model_not_found", "model was not found"),
        (litellm.RateLimitError, "model_rate_limit", "request limit"),
        (litellm.APIConnectionError, "model_unreachable", "did not answer"),
        (litellm.ContextWindowExceededError, "document_too_long", "too long"),
        (litellm.BadRequestError, "model_error", "returned an error"),
    ],
)
def test_model_failure_is_named(monkeypatch, kb_dir, error, code, words):
    exc = error(message=RAW, llm_provider="openai", model="gpt-4o-mini")
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", _raising(exc))

    result = _add_for_api(_upload(kb_dir), kb_dir)

    assert (result.status, result.reason_code) == ("failed", code)
    assert result.message.startswith("Failed to add: notes.md: ")
    assert words in result.message
    _assert_safe(result, kb_dir)


def test_wrapped_model_failure_is_named(monkeypatch, kb_dir):
    cause = litellm.AuthenticationError(message=RAW, llm_provider="openai", model="m")
    exc = RuntimeError(f"indexing failed: {RAW}")
    exc.__cause__ = cause
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", _raising(exc))

    result = _add_for_api(_upload(kb_dir), kb_dir)

    assert result.reason_code == "model_key"
    _assert_safe(result, kb_dir)


@pytest.mark.parametrize(
    ("error", "code", "words"),
    [
        (RuntimeError(RAW), "unreadable", "could not be read"),
        (ValueError("scan.pdf has no text. It is probably a scan."), "no_text", "OCR"),
        (OSError(errno.ENOSPC, "No space left on device", SERVER_PATH), "storage", "server"),
    ],
)
def test_conversion_failure_is_named(monkeypatch, kb_dir, error, code, words):
    def convert(*args, **kwargs):
        raise error

    monkeypatch.setattr("openkb.cli.convert_document", convert)

    result = _add_for_api(_upload(kb_dir), kb_dir)

    assert (result.status, result.reason_code) == ("failed", code)
    assert words in result.message
    _assert_safe(result, kb_dir)


def test_unknown_failure_shows_nothing_of_the_exception(monkeypatch, kb_dir):
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", _raising(KeyError(RAW)))

    result = _add_for_api(_upload(kb_dir), kb_dir)

    assert result.reason_code == "internal"
    assert result.message == "Failed to add: notes.md (see server logs)"


def _register_partial(kb_dir, path, **meta) -> None:
    HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
        HashRegistry.hash_file(path),
        {"name": path.name, "doc_name": "notes", "type": "md", "status": "partial", **meta},
    )


def test_failed_retry_of_a_partial_document_is_a_failed_file(monkeypatch, kb_dir):
    path = _upload(kb_dir)
    _register_partial(kb_dir, path)
    source = kb_dir / "wiki" / "sources" / "notes.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# Notes\n", encoding="utf-8")
    exc = litellm.AuthenticationError(message=RAW, llm_provider="openai", model="m")
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", _raising(exc))

    result = _add_for_api(path, kb_dir)

    assert (result.status, result.reason_code) == ("failed", "model_key")
    _assert_safe(result, kb_dir)


def test_partial_document_that_cannot_be_retried_says_so(kb_dir):
    path = _upload(kb_dir)
    _register_partial(kb_dir, path)  # its wiki/sources file is missing

    result = _add_for_api(path, kb_dir)

    assert (result.status, result.reason_code) == ("failed", "partial")
    assert "remove the document and add it again" in result.message


def test_reason_does_not_stay_for_the_next_add(monkeypatch, kb_dir):
    def convert(*args, **kwargs):
        raise RuntimeError(RAW)

    monkeypatch.setattr("openkb.cli.convert_document", convert)
    _add_for_api(_upload(kb_dir), kb_dir)

    async def compiled(*args, **kwargs):
        return True

    monkeypatch.undo()
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compiled)
    result = _add_for_api(_upload(kb_dir, "other.md"), kb_dir)

    assert (result.status, result.reason_code) == ("added", None)


@pytest.mark.parametrize("stream", ["false", "true"])
def test_add_endpoint_carries_the_reason(monkeypatch, kb_dir, stream):
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setenv("OPENKB_KB_ROOT", str(kb_dir.parent))
    monkeypatch.setenv("LLM_API_KEY", SECRET)
    exc = litellm.AuthenticationError(message=RAW, llm_provider="openai", model="m")
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", _raising(exc))
    client = TestClient(create_app(), base_url="http://localhost")

    response = client.post(
        "/api/v1/add",
        headers={"Authorization": "Bearer secret"},
        data={"kb": kb_dir.name, "stream": stream},
        files={"files": ("notes.md", b"# Notes\n\nText.\n", "text/markdown")},
    )

    assert response.status_code == 200, response.text
    if stream == "true":
        frames = response.text.split("\n\n")
        frame = next(f for f in frames if f.startswith("event: file_done"))
        item = json.loads(frame.split("data: ", 1)[1])
    else:
        item = response.json()["files"][0]
    assert item["reason_code"] == "model_key"
    assert "refused the API key" in item["message"]
    assert SECRET not in item["message"]
