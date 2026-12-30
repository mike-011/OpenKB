"""The answer of the Responses API is closed after use, or ``openkb add`` can hang (#985).

LiteLLM leaves the HTTP response open. When Python collected it while the same thread
held the lock of the connection pool, the thread waited for itself. A collection starts
at any time, so these tests start one each time the lock is taken.
"""

from __future__ import annotations

import gc
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from httpcore._synchronization import ThreadLock
from litellm.exceptions import MidStreamFallbackError

from openkb.agent import compiler, retry_policy
from openkb.config import LlmCredentialBundle

pytestmark = pytest.mark.contract

ANSWER = "It restarts every night."
_ITEM = {
    "type": "message",
    "id": "m1",
    "role": "assistant",
    "status": "completed",
    "content": [{"type": "output_text", "text": ANSWER, "annotations": []}],
}
_RESPONSE = {
    "id": "r1",
    "object": "response",
    "created_at": 0,
    "model": "gpt-5.4-pro",
    "status": "completed",
    "output": [_ITEM],
    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
}
WHOLE = [
    {
        "type": "response.output_text.delta",
        "item_id": "m1",
        "output_index": 0,
        "content_index": 0,
        "delta": ANSWER,
    },
    {"type": "response.completed", "response": _RESPONSE},
]
# What a server sends that knows only the chat API.
BROKEN = [{"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m", "choices": []}]
# What OpenAI sends when the model fails in the middle of an answer.
FAILED = [
    WHOLE[0],
    {
        "type": "response.failed",
        "response": {
            **_RESPONSE,
            "status": "failed",
            "output": [],
            "error": {"code": "server_error", "message": "The model failed."},
        },
    },
]


@pytest.fixture
def server():
    """A model server: ``(address, events)``; it sends the events as its answer."""
    events: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            data = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            payload = f"{data}data: [DONE]\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    running = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{running.server_address[1]}/v1", events
    running.shutdown()
    running.server_close()


@pytest.fixture
def responses(monkeypatch):
    """Every HTTP response of a sync client."""
    seen: list[httpx.Response] = []
    send = httpx.Client.send

    def recorded(self, *args, **kwargs):
        seen.append(send(self, *args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(httpx.Client, "send", recorded)
    monkeypatch.setattr(retry_policy, "backoff_seconds", lambda attempt: 0)
    return seen


def _ask(address: str) -> str:
    bundle = LlmCredentialBundle("fake-key", base_url=address, gateway=True)
    question = [{"role": "user", "content": "What restarts?"}]
    return compiler._llm_call("openai/gpt-5.4-pro", question, "test", bundle=bundle)


def test_the_response_is_closed_after_a_whole_answer(server, responses):
    address, events = server
    events += WHOLE
    assert _ask(address) == ANSWER
    assert [response.is_closed for response in responses] == [True]


@pytest.mark.parametrize(
    "answer,error",
    [(BROKEN, "before any terminal event"), (FAILED, "The model failed")],
    ids=["broken", "failed"],
)
def test_the_response_is_closed_after_each_failed_answer(server, responses, answer, error):
    address, events = server
    events += answer
    with pytest.raises(MidStreamFallbackError, match=error):
        _ask(address)
    assert [response.is_closed for response in responses] == [True] * retry_policy.MAX_LLM_ATTEMPTS


@pytest.mark.parametrize("answer", [WHOLE, BROKEN, FAILED], ids=["whole", "broken", "failed"])
def test_a_collection_under_the_pool_lock_does_not_need_the_lock(server, monkeypatch, answer):
    """Without the fix the marked place is where the thread waits for itself."""
    address, events = server
    events += answer
    monkeypatch.setattr(retry_policy, "backoff_seconds", lambda attempt: 0)
    # pytest keeps each log record, and with it the error and the response.
    monkeypatch.setattr(compiler.logger, "disabled", True)
    owners: dict[int, int] = {}
    collected, waits_for_itself = [], []
    enter, leave = ThreadLock.__enter__, ThreadLock.__exit__

    def enter_and_collect(lock):
        me = threading.get_ident()
        if owners.get(id(lock)) == me:
            waits_for_itself.append(True)  # the real lock would never return
            raise RuntimeError("this thread has the lock already")
        enter(lock)
        owners[id(lock)] = me
        collected.append(gc.collect())
        return lock

    def forget_and_leave(lock, *error):
        owners.pop(id(lock), None)
        leave(lock, *error)

    monkeypatch.setattr(ThreadLock, "__enter__", enter_and_collect)
    monkeypatch.setattr(ThreadLock, "__exit__", forget_and_leave)
    gc.collect()
    gc.disable()  # only the collections above, never one that comes earlier by chance
    try:
        for _ in range(2):
            try:
                _ask(address)
            except MidStreamFallbackError:
                assert answer is not WHOLE
    finally:
        gc.enable()
    assert collected, "the pool lock was not used: this test checks nothing"
    assert waits_for_itself == []
