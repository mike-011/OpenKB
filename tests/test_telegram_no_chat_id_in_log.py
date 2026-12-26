"""No chat id of Telegram's answers reaches the public log (#776)."""

from __future__ import annotations

import importlib.util
import io
import json
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "telegram_send.py"
_spec = importlib.util.spec_from_file_location("telegram_send_776", _SCRIPT)
ts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ts)

NEW_ID = -1009876543210
# The answer Telegram documents for a group that became a supergroup.
UPGRADED = {
    "ok": False,
    "error_code": 400,
    "description": "Bad Request: group chat was upgraded to a supergroup chat",
    "parameters": {"migrate_to_chat_id": NEW_ID},
}


def _failure(body: bytes, capsys, code: int | None = 400) -> str:
    """Everything the log shows when Telegram answers *body* (*code* None: HTTP 200)."""

    def opener(request, timeout=None):
        if code is None:
            return io.BytesIO(body)
        raise urllib.error.HTTPError(request.full_url, code, "x", Message(), io.BytesIO(body))

    with pytest.raises(SystemExit) as stopped:
        ts.send_message("bot", {"chat_id": "-1", "text": "x"}, opener=opener, sleep=lambda s: None)
    out = capsys.readouterr()
    return f"{stopped.value}{out.out}{out.err}"


@pytest.mark.parametrize("code", [400, None])
def test_the_new_id_of_an_upgraded_group_is_not_printed(capsys, code):
    log = _failure(json.dumps(UPGRADED).encode(), capsys, code)
    assert str(abs(NEW_ID)) not in log
    assert "400" in log and "group chat was upgraded to a supergroup chat" in log
    assert "new id" in log and "TELEGRAM_CHAT_ID" in log


def test_only_the_code_and_the_description_are_printed(capsys):
    answer = {"ok": False, "error_code": 403, "description": "Forbidden", "other": "private"}
    log = _failure(json.dumps(answer).encode(), capsys, 403)
    assert "HTTP 403" in log and "Forbidden" in log
    assert "private" not in log and "new id" not in log


@pytest.mark.parametrize("code", [400, 500])
def test_an_id_in_a_text_is_masked(capsys, code):
    for body in (
        json.dumps({"ok": False, "description": f"chat {NEW_ID} not found"}),
        f"<html>chat {NEW_ID}</html>",
        json.dumps([NEW_ID]),
    ):
        assert str(abs(NEW_ID)) not in _failure(body.encode(), capsys, code)
