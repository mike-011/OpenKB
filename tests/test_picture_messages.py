"""The way a picture from ``get_image`` takes to the model (#587).

The local server is strict: like the Chat Completions format of Qwen it refuses
a ``tool`` message whose content is not a string. LiteLLM moves pictures for
``openai/`` by itself, and leaves them in the tool message for ``litellm_proxy/``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from agents import set_tracing_disabled

from openkb.agent import chat, query
from openkb.agent.chat_session import ChatSession, load_session
from openkb.agent.skill_runner import run_skill
from openkb.config import LlmCredentialBundle
from openkb.skill.creator import run_skill_create

MODELS = ("openai/x", "litellm_proxy/x")
MODEL = MODELS[1]
PICTURES = {
    "sources/images/doc/схема.png": b"\x89PNG one",
    "sources/images/doc/chart.png": b"\x89PNG two",
}
SCHEME, CHART = PICTURES


def _data_url(path: str) -> str:
    return "data:image/png;base64," + base64.b64encode(PICTURES[path]).decode()


def _calls(*calls: tuple[str, dict]) -> dict:
    return {
        "tool_calls": [
            {
                "index": i,
                "id": f"call_{name}_{i}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for i, (name, args) in enumerate(calls)
        ]
    }


def _look(*paths: str) -> dict:
    return _calls(*(("get_image", {"image_path": path}) for path in paths))


ANSWER = {"content": "The scheme shows a pump."}


@pytest.fixture
def server(monkeypatch):
    """A strict server that gives ``answers`` in turn and keeps the messages."""
    set_tracing_disabled(True)  # as the CLI and the API do
    answers: list[dict] = []
    asked: list[list[dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body["messages"])
            if any(m["role"] == "tool" and type(m["content"]) is not str for m in body["messages"]):
                self._send(400, "application/json", {"error": {"message": "tool content"}})
                return
            message = {"role": "assistant", "content": None, **answers.pop(0)}
            reason = "tool_calls" if message.get("tool_calls") else "stop"
            reply = {"id": "1", "created": 1, "model": "x"}
            if body.get("stream"):
                choice = {"index": 0, "delta": message, "finish_reason": reason}
                chunk = {**reply, "object": "chat.completion.chunk", "choices": [choice]}
                self._send(200, "text/event-stream", chunk)
            else:
                choice = {"index": 0, "message": message, "finish_reason": reason}
                self._send(
                    200,
                    "application/json",
                    {**reply, "object": "chat.completion", "choices": [choice]},
                )

        def _send(self, status, kind, payload):
            text = json.dumps(payload)
            if kind == "text/event-stream":
                text = f"data: {text}\n\ndata: [DONE]\n\n"
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}/v1"
    for name in ("OPENAI_API_KEY", "LITELLM_PROXY_API_KEY"):
        monkeypatch.setenv(name, "x")
    for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL", "LITELLM_PROXY_API_BASE"):
        monkeypatch.setenv(name, base)
    yield answers, asked, base
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def kb(kb_dir):
    for path, data in PICTURES.items():
        file = kb_dir / "wiki" / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    return kb_dir


def _check(messages: list[dict], *paths: str) -> None:
    """The last messages are one text per tool call, then the pictures."""
    *before, pictures = messages[-len(paths) - 1 :]
    assert [m["role"] for m in before] == ["tool"] * len(paths)
    for message, path in zip(before, paths, strict=True):
        assert path in message["content"]
    assert pictures["role"] == "user"
    parts = pictures["content"]
    assert [p["image_url"]["url"] for p in parts if p["type"] == "image_url"] == [
        _data_url(path) for path in paths
    ]
    # Each picture stands behind its name, so the model can tell them apart.
    for i, path in enumerate(paths):
        assert path in parts[2 * i]["text"]


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("stream", [False, True])
def test_question(kb, server, stream, model):
    answers, asked, _ = server
    answers += [_look(SCHEME), ANSWER]
    answer = asyncio.run(query.run_query("Что на схеме?", kb, model, stream=stream))
    assert answer == ANSWER["content"]
    _check(asked[1], SCHEME)


def test_question_with_the_settings_of_the_api(kb, server):
    answers, asked, base = server
    answers += [_look(SCHEME), ANSWER]
    bundle = LlmCredentialBundle(api_key="x", base_url=base)
    run_config = query.build_run_config_from_bundle(MODEL, bundle)
    agent = query.build_query_agent(str(kb / "wiki"), MODEL, bundle=bundle)

    async def ask():
        events = query.iter_agent_response_events(agent, "Що на схемі?", run_config=run_config)
        return [event async for event in events]

    assert asyncio.run(ask())[-1]["data"]["answer"] == ANSWER["content"]
    _check(asked[1], SCHEME)


def test_two_pictures_at_once(kb, server):
    answers, asked, _ = server
    answers += [_look(SCHEME, CHART), ANSWER]
    asyncio.run(query.run_query("Compare them", kb, MODEL))
    _check(asked[1], SCHEME, CHART)


def test_picture_that_does_not_exist(kb, server):
    answers, asked, _ = server
    answers += [_look("sources/images/doc/none.png"), ANSWER]
    asyncio.run(query.run_query("What is it?", kb, MODEL))
    assert asked[1][-1]["role"] == "tool"
    assert "not found" in asked[1][-1]["content"]


NOT_AN_OBJECT = ["null", "[]", '"a.png"', "5"]


def _bad_look(arguments: str) -> dict:
    call = _look(SCHEME)
    call["tool_calls"][0]["id"] = "call_bad"  # the SDK refuses an id used twice
    call["tool_calls"][0]["function"]["arguments"] = arguments
    return call


@pytest.mark.parametrize("arguments", NOT_AN_OBJECT)
def test_question_when_the_arguments_are_not_an_object(kb, server, arguments):
    """The model gets the error back and can go on; the question is not lost."""
    answers, asked, _ = server
    answers += [_bad_look(arguments), _look(SCHEME), ANSWER]
    answer = asyncio.run(query.run_query("What is it?", kb, MODEL))
    assert answer == ANSWER["content"]
    assert type(asked[1][-1]["content"]) is str
    _check(asked[2], SCHEME)


@pytest.mark.parametrize("arguments", NOT_AN_OBJECT)
def test_chat_is_saved_when_the_arguments_are_not_an_object(kb, server, arguments):
    answers, _, _ = server
    answers += [_bad_look(arguments), ANSWER]
    session = ChatSession.new(kb, MODEL, "en")
    _turn(kb, session, "What is it?")
    loaded = load_session(kb, session.id)
    assert loaded.user_turns == ["What is it?"]
    assert loaded.assistant_texts == [ANSWER["content"]]


def _turn(kb, session: ChatSession, text: str) -> None:
    agent = chat.build_chat_agent(kb, session.model)
    asyncio.run(chat._run_turn(agent, session, text, chat._build_style(False), config={}))


def test_chat_and_the_next_question_after_loading(kb, server):
    answers, asked, _ = server
    answers += [_look(SCHEME), ANSWER, {"content": "Yes."}]
    session = ChatSession.new(kb, MODEL, "en")
    _turn(kb, session, "What is on the scheme?")
    _check(asked[1], SCHEME)

    assert "base64" not in session.path.read_text(encoding="utf-8")
    loaded = load_session(kb, session.id)
    assert loaded.user_turns == ["What is on the scheme?"]
    _turn(kb, loaded, "Are you sure?")
    # The saved chat holds only questions that the user typed.
    assert [m["content"] for m in asked[2] if m["role"] == "user"] == [
        "What is on the scheme?",
        "Are you sure?",
    ]
    assert SCHEME in next(m["content"] for m in asked[2] if m["role"] == "tool")
    assert loaded.assistant_texts == [ANSWER["content"], "Yes."]


@pytest.mark.parametrize(
    "part",
    [
        {"type": "input_image", "image_url": _data_url(SCHEME)},
        {"type": "input_text", "text": f"Image output omitted. Source path: {SCHEME}."},
    ],
    ids=["with the picture", "without the picture"],
)
def test_chat_saved_before(kb, server, part):
    answers, asked, _ = server
    answers.append({"content": "Yes."})
    session = ChatSession.new(kb, MODEL, "en")
    session.history = [
        {"role": "user", "content": "What is on the scheme?"},
        {
            "type": "function_call",
            "call_id": "c1",
            "name": "get_image",
            "arguments": json.dumps({"image_path": SCHEME}),
        },
        {"type": "function_call_output", "call_id": "c1", "output": [part]},
        {"role": "assistant", "content": "A pump."},
    ]
    session.save()
    _turn(kb, load_session(kb, session.id), "Are you sure?")
    assert SCHEME in next(m["content"] for m in asked[0] if m["role"] == "tool")
    assert asked[0][-1] == {"role": "user", "content": "Are you sure?"}


def test_making_a_skill(kb, server):
    answers, asked, _ = server
    answers += [
        _look(SCHEME, CHART),
        _calls(("write_skill_file", {"path": "SKILL.md", "content": "---\nname: pump\n---\n"})),
        ANSWER,
    ]
    asyncio.run(run_skill_create(kb_dir=kb, skill_name="pump", intent="pumps", model=MODEL))
    _check(asked[1], SCHEME, CHART)
    # The pictures stay behind their own tool calls when the work goes on.
    assert [m["role"] for m in asked[2][2:]] == [
        "assistant",
        "tool",
        "tool",
        "user",
        "assistant",
        "tool",
    ]


def test_running_a_skill(kb, server):
    answers, asked, _ = server
    skill = kb / "skills" / "report"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: report\ndescription: d\n---\nWrite it.\n")
    answers += [_look(SCHEME), ANSWER]
    asyncio.run(run_skill(skill_name="report", intent="pumps", kb_dir=kb, model=MODEL))
    _check(asked[1], SCHEME)
