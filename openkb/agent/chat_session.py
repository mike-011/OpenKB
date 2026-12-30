"""Chat session persistence for `openkb chat`.

Each session lives in ``<kb>/.openkb/chats/<id>.json`` and stores a sanitized
agent-SDK history (from ``RunResult.to_input_list()``) alongside the user
messages and full assistant replies kept as plain strings for display and
export. Large tool-returned image payloads are replaced with lightweight
references before the history is reused or persisted.
"""

from __future__ import annotations

import json
import os
import random
import re
import string
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator, AsyncIterator, Callable

from openkb.locks import flock, funlock
from openkb.login_links import without_logins

_IMAGE_HISTORY_NOTE = "Image output omitted from chat history to avoid persisting raw data URLs."


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gen_id() -> str:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    rand = "".join(random.choices(string.ascii_lowercase + string.digits, k=3))
    return f"{ts}-{rand}"


def chats_dir(kb_dir: Path) -> Path:
    return kb_dir / ".openkb" / "chats"


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _session_file(kb_dir: Path, session_id: str) -> Path:
    """Return ``chats_dir/<session_id>.json``, refusing ids that escape it.

    Session ids are generated tokens (see ``_gen_id``); anything else may be a
    crafted traversal payload. Two layers guard the join: the id must match
    ``_SESSION_ID_RE``, and the resolved path must stay inside the chats
    directory. The containment check is spelled with ``os.path.realpath``
    (follows symlinks) and an anchored prefix (``os.path.join(root, "")``
    appends the separator, so a sibling like ``<chats>-evil`` cannot match).
    """
    if not _SESSION_ID_RE.fullmatch(session_id):
        raise ValueError(f"Invalid session id: {session_id!r}")
    root = os.path.realpath(chats_dir(kb_dir))
    resolved = os.path.realpath(chats_dir(kb_dir) / f"{session_id}.json")
    if not resolved.startswith(os.path.join(root, "")):
        raise ValueError(f"Invalid session id: {session_id!r}")
    return Path(resolved)


def _title_from(msg: str, limit: int = 60) -> str:
    msg = " ".join(msg.strip().split())
    if len(msg) <= limit:
        return msg
    return msg[: limit - 1] + "\u2026"


def _image_history_placeholder(image_path: str | None) -> dict[str, str]:
    text = _IMAGE_HISTORY_NOTE
    if image_path:
        text += f" Source path: {image_path}."
    text += " Call get_image again if you need to inspect it."
    return {"type": "input_text", "text": text}


def _extract_get_image_path(item: dict[str, Any]) -> str | None:
    if item.get("type") != "function_call" or item.get("name") != "get_image":
        return None
    arguments = item.get("arguments")
    if not isinstance(arguments, str):
        return None
    try:
        payload = json.loads(arguments)
    except json.JSONDecodeError:
        return None
    # The model may send valid JSON that is not an object: "null", "[]".
    image_path = payload.get("image_path") if isinstance(payload, dict) else None
    if isinstance(image_path, str) and image_path:
        return image_path
    return None


def _sanitize_history_value(value: Any, image_path: str | None = None) -> Any:
    if isinstance(value, list):
        return [_sanitize_history_value(item, image_path) for item in value]
    if not isinstance(value, dict):
        return value

    if value.get("type") == "input_image":
        image_url = value.get("image_url")
        if isinstance(image_url, str) and image_url.startswith("data:"):
            return _image_history_placeholder(image_path)

    return {key: _sanitize_history_value(item, image_path) for key, item in value.items()}


def sanitize_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip large image payloads from model history while keeping a re-fetch hint."""
    image_paths_by_call_id: dict[str, str] = {}
    sanitized: list[dict[str, Any]] = []

    for item in history:
        if not isinstance(item, dict):
            sanitized.append(item)
            continue

        image_path = _extract_get_image_path(item)
        call_id = item.get("call_id")
        if image_path and isinstance(call_id, str):
            image_paths_by_call_id[call_id] = image_path

        history_image_path = None
        if item.get("type") == "function_call_output" and isinstance(call_id, str):
            history_image_path = image_paths_by_call_id.get(call_id)

        sanitized.append(_sanitize_history_value(item, history_image_path))

    return sanitized


@dataclass
class ChatSession:
    id: str
    created_at: str
    updated_at: str
    model: str
    language: str
    title: str
    turn_count: int
    history: list[dict[str, Any]]
    user_turns: list[str]
    assistant_texts: list[str]
    # Per-turn ordered trace (narration text + tool reads), parallel to
    # assistant_texts. Empty for turns saved before this existed (and for
    # CLI-recorded turns): the frontend falls back to the flat text for those.
    assistant_traces: list[list[dict[str, Any]]]
    path: Path

    @classmethod
    def new(cls, kb_dir: Path, model: str, language: str) -> "ChatSession":
        now = _utcnow_iso()
        sid = _gen_id()
        return cls(
            id=sid,
            created_at=now,
            updated_at=now,
            model=model,
            language=language,
            title="",
            turn_count=0,
            history=[],
            user_turns=[],
            assistant_texts=[],
            assistant_traces=[],
            path=chats_dir(kb_dir) / f"{sid}.json",
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "model": self.model,
            "language": self.language,
            "title": self.title,
            "turn_count": self.turn_count,
            "history": self.history,
            "user_turns": self.user_turns,
            "assistant_texts": self.assistant_texts,
            "assistant_traces": self.assistant_traces,
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def record_turn(
        self,
        user_message: str,
        assistant_text: str,
        new_history: list[dict[str, Any]],
        trace: list[dict[str, Any]] | None = None,
    ) -> None:
        # A password in a link must not reach the session file or /save (#843).
        user_message, assistant_text, new_history, trace = without_logins(
            [user_message, assistant_text, new_history, trace]
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Two tabs, or the web and the terminal, may answer in the same chat.
        with (self.path.parent / ".lock").open("a") as lock:
            flock(lock, exclusive=True)
            try:
                new_history = self._add_to_newer_turns(new_history)
                self._save_turn(user_message, assistant_text, new_history, trace)
            finally:
                funlock(lock)

    def _add_to_newer_turns(self, new_history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Take over turns saved since this session was loaded.

        Returns their history followed by the items of the turn being recorded.
        """
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return new_history
        if len(saved.get("user_turns", [])) <= len(self.user_turns):
            return new_history
        added = new_history[len(self.history) :]
        self.title = saved.get("title", "")
        self.user_turns = saved["user_turns"]
        self.assistant_texts = saved.get("assistant_texts", [])
        self.assistant_traces = saved.get("assistant_traces", [])
        return saved.get("history", []) + added

    def _save_turn(
        self,
        user_message: str,
        assistant_text: str,
        new_history: list[dict[str, Any]],
        trace: list[dict[str, Any]] | None,
    ) -> None:
        self.history = sanitize_history(new_history)
        self.user_turns.append(user_message)
        self.assistant_texts.append(assistant_text)
        # Keep assistant_traces aligned 1:1 with assistant_texts. A session
        # created before traces existed (or via the CLI, which passes none)
        # back-fills empty traces for its earlier turns so index i always maps
        # to the same turn; an empty trace makes the frontend fall back to the
        # flat assistant_text for that turn.
        while len(self.assistant_traces) < len(self.assistant_texts) - 1:
            self.assistant_traces.append([])
        self.assistant_traces.append(trace or [])
        self.turn_count = len(self.user_turns)
        if not self.title:
            self.title = _title_from(user_message)
        self.updated_at = _utcnow_iso()
        self.save()


def load_session(kb_dir: Path, session_id: str) -> ChatSession:
    path = _session_file(kb_dir, session_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    return ChatSession(
        id=data["id"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        model=data["model"],
        language=data.get("language", "en"),
        title=data.get("title", ""),
        turn_count=data.get("turn_count", 0),
        history=sanitize_history(data.get("history", [])),
        user_turns=data.get("user_turns", []),
        assistant_texts=data.get("assistant_texts", []),
        assistant_traces=data.get("assistant_traces", []),
        path=path,
    )


async def keep_unfinished_turn(
    make_events: Callable[[], AsyncIterator[dict[str, Any]]], session: ChatSession, message: str
) -> AsyncGenerator[dict[str, Any], None]:
    """Pass the events of a turn on; save a turn that is stopped or fails (#719).

    A finished turn is recorded by the events themselves. An unfinished one is
    saved with its question, the part of the answer that arrived and a last
    trace step of kind ``stopped`` or ``failed``.
    """
    from openkb.agent.chat import _TRACE_READ_TOOLS  # chat.py imports this module

    turns = session.turn_count
    answer = ""
    trace: list[dict[str, Any]] = []
    end = "stopped"
    try:
        async for event in make_events():
            kind, data = event["event"], event["data"]
            if kind == "delta" and data.get("text"):
                answer += data["text"]
                if trace and trace[-1]["kind"] == "text":
                    trace[-1]["text"] += data["text"]
                else:
                    trace.append({"kind": "text", "text": data["text"]})
            elif kind == "tool_call" and data.get("name") in _TRACE_READ_TOOLS:
                arguments = data.get("arguments")
                trace.append({"kind": "tool", "name": data["name"], "arguments": arguments})
            elif kind == "reset":
                # A new attempt: nothing of the failed one belongs to the turn.
                answer = ""
                trace.clear()
            yield event
    except Exception:
        end = "failed"
        raise
    finally:
        if session.turn_count == turns:
            asked = [{"role": "user", "content": message}]
            if answer:
                asked.append({"role": "assistant", "content": answer})
            session.record_turn(
                message, answer, session.history + asked, trace=[*trace, {"kind": end}]
            )


_UNFINISHED_NOTES = {
    "stopped": "stopped, the answer is not complete",
    "failed": "failed, the answer is not complete",
}


def unfinished_note(session: ChatSession, index: int) -> str | None:
    """What to say about the turn at *index* when it did not finish (#723)."""
    traces = session.assistant_traces
    trace = traces[index] if index < len(traces) else []
    return _UNFINISHED_NOTES.get(trace[-1].get("kind", "")) if trace else None


def answers_with_notes(session: ChatSession) -> list[str]:
    """The answers for a transcript, each unfinished one with its note."""
    answers = []
    for index, answer in enumerate(session.assistant_texts):
        note = unfinished_note(session, index)
        answers.append(f"{answer}\n\n_({note})_".lstrip() if note else answer)
    return answers


def list_sessions(kb_dir: Path) -> list[dict[str, Any]]:
    """Return session metadata dicts, most recently updated first."""
    d = chats_dir(kb_dir)
    if not d.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in d.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append(
            {
                "id": data.get("id", p.stem),
                "title": data.get("title", ""),
                "turn_count": data.get("turn_count", 0),
                "updated_at": data.get("updated_at", ""),
                "model": data.get("model", ""),
            }
        )
    out.sort(key=lambda s: (s["updated_at"], s["id"]), reverse=True)
    return out


def resolve_session_id(kb_dir: Path, query: str) -> str | None:
    """Resolve a query to a full session id.

    ``query`` may be:
    - ``"__latest__"`` — returns the most recently updated session id.
    - A full session id — returned as-is if it exists.
    - A unique prefix of a session id — expanded to the full id.

    Returns ``None`` if no session matches. Raises ``ValueError`` when a
    prefix is ambiguous.
    """
    sessions = list_sessions(kb_dir)
    if not sessions:
        return None
    if query == "__latest__":
        return sessions[0]["id"]
    for s in sessions:
        if s["id"] == query:
            return s["id"]
    matches = [s["id"] for s in sessions if s["id"].startswith(query)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous session prefix '{query}' matches: {', '.join(matches)}")
    return None


def delete_session(kb_dir: Path, session_id: str) -> bool:
    path = _session_file(kb_dir, session_id)
    if path.exists():
        path.unlink()
        return True
    return False


def relative_time(iso_str: str) -> str:
    """Render an ISO-8601 timestamp as a short relative string."""
    try:
        t = datetime.strptime(iso_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return iso_str or ""
    now = datetime.now(timezone.utc)
    seconds = int((now - t).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 86400 * 7:
        return f"{seconds // 86400}d ago"
    return t.strftime("%Y-%m-%d")
