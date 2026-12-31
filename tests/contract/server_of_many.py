"""One API server with several knowledge bases, run as a process of its own.

Usage: ``python server_of_many.py <root> <spec>``. ``spec`` is JSON:
``{"kbs": {name: {"config": yaml, "env": [lines]}}, "steps": [[action, kb], ...]}``.
Model settings that leak between knowledge bases are state of the process, so
the server must not share one with the tests.

Every address is a stub in this process. ``{name}`` in a line of ``env`` or in
``config`` becomes the address of the stub of that name, and a request to any
other host ends at the stub ``public``. The answer on stdout is one JSON line
per step: the model requests it made, and what it changed in the process.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import fitz
import httpx
import litellm
import pageindex.utils  # noqa: F401  (sets variables on its first import: before the baseline)
import yaml
from fastapi.testclient import TestClient

from openkb import config as config_module
from openkb import context_length
from openkb.api import create_app
from openkb.connectors.backend import RemoteObject

HEADERS = {"Authorization": "Bearer token"}
PLAN = json.dumps(
    {"description": "d", "content": "Stub answer.", "create": [], "update": [], "related": []}
)
SLIDES = "".join(
    f'<section class="slide" data-type="{kind}"><h1>One</h1><p>Text.</p></section>'
    for kind in ("cover", "thesis", "data", "quote", "closing")
)
DECK = f"<!doctype html><html><body>{SLIDES}</body></html>"
SKILL = "---\nname: made\ndescription: A skill.\n---\n\n# Made\n"
# Constants OpenKB sets for every knowledge base alike.
SAME_FOR_ALL = {"num_retries", "drop_params"}

requests: list[dict] = []


def _tool_call(body: dict) -> tuple[str, dict] | None:
    """The tool an agent run calls next, so that a skill and a deck get written."""
    tools = {tool["function"]["name"] for tool in body.get("tools") or []}
    done = sum(message["role"] == "tool" for message in body["messages"])
    if "write_skill_file" in tools:
        calls = [
            ("query_wiki", {"question": "What is in the wiki?"}),
            ("write_skill_file", {"path": "SKILL.md", "content": SKILL}),
        ]
    elif "write_file" in tools:
        words = re.split(r"[^\w./-]", json.dumps(body["messages"]))
        decks = [w for w in words if w.startswith("output/decks/") and w.endswith(".html")]
        # A chat has the tool too, but names no deck.
        calls = [("write_file", {"path": path, "content": DECK}) for path in decks[:1]]
    else:
        calls = []
    return calls[done] if done < len(calls) else None


def _chat_answer(body: dict) -> tuple[bytes, str]:
    call = _tool_call(body)
    message: dict = {"role": "assistant", "content": None if call else PLAN}
    if call:
        function = {"name": call[0], "arguments": json.dumps(call[1])}
        message["tool_calls"] = [
            {"index": 0, "id": f"c{len(requests)}", "type": "function", "function": function}
        ]
    reason = "tool_calls" if call else "stop"
    base = {"id": "x", "created": 0, "model": body["model"]}
    if body.get("stream"):
        head = {**base, "object": "chat.completion.chunk"}
        chunks = [
            {"index": 0, "delta": message},
            {"index": 0, "delta": {}, "finish_reason": reason},
        ]
        data = "".join(f"data: {json.dumps({**head, 'choices': [c]})}\n\n" for c in chunks)
        return (data + "data: [DONE]\n\n").encode(), "text/event-stream"
    choice = {"index": 0, "message": message, "finish_reason": reason}
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    full = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
    return json.dumps(full).encode(), "application/json"


def _stub(name: str) -> str:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
            body = json.loads(raw)
            requests.append(
                {
                    "stub": name,
                    "host": self.headers.get("X-Asked-Host"),
                    "path": self.path,
                    "model": body.get("model"),
                    "key": self.headers.get("Authorization", "").removeprefix("Bearer "),
                    "header": self.headers.get("X-Kb"),
                    "texts_of": sorted(set(re.findall(r"text-of-(\w+)", raw))),
                }
            )
            payload, kind = _chat_answer(body)
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def _send_public_hosts_to(address: str) -> None:
    """No request leaves this machine; the host it was meant for is written down."""
    port = httpx.URL(address).port

    def redirect(request: httpx.Request) -> None:
        if request.url.host not in ("127.0.0.1", "localhost"):
            request.headers["X-Asked-Host"] = request.url.host
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)

    send, asend = httpx.Client.send, httpx.AsyncClient.send

    def sync_send(self, request, **kwargs):
        # The test client of the server is an httpx client too.
        if not isinstance(self, TestClient):
            redirect(request)
        return send(self, request, **kwargs)

    async def async_send(self, request, **kwargs):
        redirect(request)
        return await asend(self, request, **kwargs)

    httpx.Client.send, httpx.AsyncClient.send = sync_send, async_send


class _Bucket:
    """Stands for S3: every listing shows one new object."""

    count = 0

    def __init__(self, binding, *args):
        self.binding = binding

    def list_objects(self):
        type(self).count += 1
        name = f"remote{self.count}.md"
        return [RemoteObject(f"s3://{self.binding.bucket}/docs/{name}", name, name, name)]

    def download(self, obj, dest):
        owner = self.binding.bucket.removeprefix("bucket-")
        dest.write_text(f"# Remote\n\ntext-of-{owner} {obj.name}\n", encoding="utf-8")


def _make_kb(root: Path, name: str, spec: dict, stubs: dict[str, str]) -> None:
    kb = root / name
    for part in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / part).mkdir(parents=True)

    def filled(text: str) -> str:
        return re.sub(r"\{(\w+)\}", lambda match: stubs[match.group(1)], text)

    settings = yaml.safe_load(filled(spec["config"])) | {"pageindex_threshold": 3}
    (kb / ".openkb" / "config.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    (kb / "wiki" / "index.md").write_text("# Index\n\n## Documents\n\n## Concepts\n")
    bucket = ["OPENKB_S3_ACCESS_KEY_ID=fake-id-000", "OPENKB_S3_SECRET_ACCESS_KEY=fake-secret-000"]
    (kb / ".env").write_text("\n".join([*map(filled, spec["env"]), *bucket, ""]))


def _long_pdf(kb: str, number: int) -> bytes:
    with fitz.open() as pdf:
        for page in range(1, 5):
            text = (
                f"{page}. Chapter {page}\n\ntext-of-{kb} document {number}\n" + "Some words. " * 4
            )
            pdf.new_page().insert_text((72, 72), text)
        return pdf.tobytes()


class Actions:
    """Every action of the REST API that can ask a model."""

    def __init__(self, client: TestClient, root: Path):
        self.client, self.root, self.number = client, root, 0

    def run(self, action: str, kb: str) -> None:
        self.number += 1
        getattr(self, action)(kb, self.number)

    def _post(self, path: str, body: dict, **kwargs) -> dict | str:
        response = self.client.post(f"/api/v1/{path}", headers=HEADERS, json=body, **kwargs)
        assert response.status_code == 200, f"{path}: {response.status_code} {response.text}"
        assert "event: error" not in response.text, response.text
        return response.text if body.get("stream") else response.json()

    def _add(self, kb: str, name: str, data: bytes) -> None:
        response = self.client.post(
            "/api/v1/add",
            headers=HEADERS,
            data={"kb": kb, "stream": "false"},
            files=[("files", (name, data))],
        )
        assert response.json()["files"][0]["status"] == "added", response.text

    def add(self, kb, n):
        self._add(kb, f"notes{n}.md", f"# Notes\n\ntext-of-{kb} number {n}\n".encode())

    def add_long(self, kb, n):
        self._add(kb, f"book{n}.pdf", _long_pdf(kb, n))

    def query(self, kb, n):
        self._post("query", {"kb": kb, "question": f"text-of-{kb}?", "stream": False})

    def query_stream(self, kb, n):
        self._post("query", {"kb": kb, "question": f"text-of-{kb}?", "stream": True})

    def chat(self, kb, n):
        self._post("chat", {"kb": kb, "message": f"text-of-{kb}?", "stream": False})

    def chat_stream(self, kb, n):
        self._post("chat", {"kb": kb, "message": f"text-of-{kb}?", "stream": True})

    def lint(self, kb, n):
        report = self._post("lint", {"kb": kb})
        assert not report["skipped"], report

    def recompile(self, kb, n):
        answer = self._post("recompile", {"kb": kb, "all_docs": True})
        assert answer["recompiled"], answer

    def skill(self, kb, n):
        body = {"kb": kb, "name": f"made-{n}", "intent": f"text-of-{kb}", "stream": False}
        self._post("skill", body)

    def deck(self, kb, n):
        body = {"kb": kb, "name": f"deck-{n}", "intent": f"text-of-{kb}", "stream": False}
        self._post("deck", body)

    def sync(self, kb, n):
        answer = self._post("connectors/sync", {"kb": kb})
        assert answer["results"][0]["added"] == 1, answer

    def watch(self, kb, n):
        self._post("watch/start", {"kb": kb, "debounce": 0.1})
        try:
            self._drop(kb, f"dropped{n}")
        finally:
            self._post("watch/stop", {"kb": kb})

    def _drop(self, kb: str, name: str) -> None:
        file = self.root / kb / "raw" / f"{name}.md"
        file.write_text(f"# Dropped\n\ntext-of-{kb} {name}\n", encoding="utf-8")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status = self._post("watch/status", {"kb": kb})
            if any(status["counters"].values()):
                assert status["counters"]["added"] == 1, status
                return
            time.sleep(0.05)
        raise AssertionError(f"the watcher did not add {file}")


def _process_state() -> dict[str, str]:
    """Model settings of the process; with them one request changes the next."""
    simple = (str, int, float, bool, dict, type(None))
    state = {f"env {name}": value for name, value in os.environ.items()}
    # A copy: a thread of LiteLLM may still fill the module after a step (#1194).
    for name, value in vars(litellm).copy().items():
        if isinstance(value, simple) and not name.startswith("_") and name not in SAME_FOR_ALL:
            # The tables of models are large, and LiteLLM fills them on use.
            if not isinstance(value, dict) or len(value) < 20:
                state[f"litellm {name}"] = repr(value)
    for getter in (
        config_module.get_extra_headers,
        config_module.get_timeout,
        config_module.get_parallel_tool_calls,
        context_length.get_context_length,
    ):
        state[f"openkb {getter.__name__}"] = repr(getter())
    return state


def main(root: Path, spec: dict) -> None:
    os.environ["OPENKB_API_TOKEN"] = "token"
    stubs = {name: _stub(name) for name in [*spec["kbs"], "public"]}
    for name, kb in spec["kbs"].items():
        _make_kb(root, name, kb, stubs)
    _send_public_hosts_to(stubs["public"])

    import openkb.api_helpers
    import openkb.connectors.sync

    openkb.api_helpers.resolve_kb_alias = lambda name: root / name
    openkb.connectors.sync.S3Backend = _Bucket

    litellm.token_counter(model="gpt-4o", text="x")  # sets TIKTOKEN_CACHE_DIR once
    with TestClient(create_app(), base_url="http://localhost") as client:
        actions = Actions(client, root)
        for name in spec["kbs"]:
            body = {"kb": name, "name": "docs", "bucket": f"bucket-{name}", "region": "eu-west-1"}
            answer = client.post("/api/v1/connectors", headers=HEADERS, json=body)
            assert answer.status_code == 200, answer.text
        for step in spec["steps"]:
            before = _process_state()
            requests.clear()
            # A step is one [action, kb], or a list of them that run at once.
            pairs = step if isinstance(step[0], list) else [step]
            error = None
            with ThreadPoolExecutor(len(pairs)) as pool:
                for job in [pool.submit(actions.run, *pair) for pair in pairs]:
                    if job.exception() is not None:
                        error = f"{type(job.exception()).__name__}: {job.exception()}"[:2000]
            after = _process_state()
            changed = sorted(key for key in after if after[key] != before.get(key, after[key]))
            changed += sorted(key for key in after if key not in before)
            print(
                json.dumps(
                    {"step": step, "error": error, "requests": list(requests), "changed": changed}
                ),
                flush=True,
            )


if __name__ == "__main__":
    main(Path(sys.argv[1]), json.loads(sys.argv[2]))
