"""A failed chat request without streaming names its session (#866)."""

from __future__ import annotations

import pytest

from openkb.agent.chat_session import load_session, unfinished_note
from tests.test_api import _auth, _client, _events_from_sse, _use_named_kb


def _fail_turn(monkeypatch) -> None:
    async def events(agent, input_data, **kwargs):
        raise RuntimeError("secret /srv/path")
        yield  # pragma: no cover - makes this a generator

    monkeypatch.setattr("openkb.api.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.api_helpers.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.agent.chat.iter_agent_response_events", events)


def _ask(client, kb, **extra):
    return client.post(
        "/api/v1/chat",
        json={"kb": kb, "message": "What is it?", "stream": False, **extra},
        headers=_auth(),
    )


def test_a_failed_first_turn_gives_the_session_id(monkeypatch, kb_dir):
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)
    _fail_turn(monkeypatch)

    response = _ask(client, kb)

    assert response.status_code == 500
    body = response.json()
    assert set(body) == {"detail", "session_id"}
    assert "secret" not in body["detail"]
    saved = load_session(kb_dir, body["session_id"])
    assert saved.user_turns == ["What is it?"]
    assert unfinished_note(saved, 0) == "failed, the answer is not complete"

    # The id works for the next request.
    again = _ask(client, kb, session_id=body["session_id"])
    assert again.json()["session_id"] == body["session_id"]
    assert load_session(kb_dir, body["session_id"]).turn_count == 2


def test_both_forms_keep_the_question_the_same_way(monkeypatch, kb_dir):
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)
    _fail_turn(monkeypatch)

    plain = load_session(kb_dir, _ask(client, kb).json()["session_id"])
    events = _events_from_sse(_ask(client, kb, stream=True).text)
    streamed = load_session(kb_dir, events[0]["data"]["session_id"])

    assert streamed.user_turns == plain.user_turns
    assert streamed.assistant_texts == plain.assistant_texts
    assert streamed.assistant_traces == plain.assistant_traces


@pytest.mark.parametrize("turns", [0, 1])
def test_the_id_is_given_only_for_a_saved_session(monkeypatch, kb_dir, turns):
    """A request that fails before the turn leaves a new session unsaved."""
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)
    extra = {}
    if turns:
        _fail_turn(monkeypatch)
        extra["session_id"] = _ask(client, kb).json()["session_id"]

    def full_disk(*args):
        raise OSError("no space")

    monkeypatch.setattr("openkb.api.append_log", full_disk)
    body = _ask(client, kb, **extra).json()

    assert body.get("session_id") == extra.get("session_id")
    assert body["detail"]
