"""A small S3 server on loopback for tests: ListObjectsV2, HEAD and GET.

``answer`` may replace any answer: it gets the server, the parsed URL and the
query, and returns ``(status, body, headers)`` or ``None`` for the normal one.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import SplitResult, parse_qs, quote, unquote, urlsplit

from openkb.state import HashRegistry

Answer = tuple[int, bytes, dict[str, str]]


class S3TestServer:
    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.requests: list[str] = []
        self.answer: Callable[[S3TestServer, SplitResult, dict], Answer | None] | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                return

            def do_GET(self) -> None:
                outer.requests.append(f"{self.command} {self.path}")
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                found = outer.answer(outer, parts, query) if outer.answer else None
                status, body, headers = found or outer._normal(parts, query)
                self.send_response(status)
                for key, value in headers.items():
                    if value:  # an empty Content-Length sends none
                        self.send_header(key, value)
                if "Content-Length" not in headers:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_HEAD = do_GET

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self.port = self._httpd.server_port
        self.url = f"http://127.0.0.1:{self.port}"

    def _normal(self, parts: SplitResult, query: dict) -> Answer:
        key = unquote(parts.path).lstrip("/").partition("/")[2]
        if not key:
            prefix = query.get("prefix", [""])[0]
            rows = "".join(
                f"<Contents><Key>{quote(name)}</Key><ETag>&quot;{_etag(data)}&quot;</ETag>"
                f"<Size>{len(data)}</Size></Contents>"
                for name, data in sorted(self.objects.items())
                if name.startswith(prefix)
            )
            return listing(f"<IsTruncated>false</IsTruncated>{rows}")
        data = self.objects.get(key)
        if data is None:
            return 404, b"<Error><Code>NoSuchKey</Code></Error>", {}
        return 200, data, {"ETag": f'"{_etag(data)}"'}

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _etag(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def listing(fields: str, root: str = "ListBucketResult") -> Answer:
    namespace = "http://s3.amazonaws.com/doc/2006-03-01/"
    body = f"<{root} xmlns='{namespace}'><EncodingType>url</EncodingType>{fields}</{root}>"
    return 200, body.encode(), {"Content-Type": "application/xml"}


def make_kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").touch()
    (kb / "wiki").mkdir()
    (kb / ".env").write_text(
        "OPENKB_S3_ACCESS_KEY_ID=AKIA_TEST\nOPENKB_S3_SECRET_ACCESS_KEY=secret-test\n",
        encoding="utf-8",
    )
    return kb


def registry(kb: Path) -> HashRegistry:
    return HashRegistry(kb / ".openkb" / "hashes.json")


def documents(kb: Path) -> dict[str, str]:
    """Identity -> content of every document of the stand-in compiler below."""
    return {str(m["path"]): str(m["text"]) for m in registry(kb).all_entries().values()}


def add_document(path: Path, kb_dir: Path, identity: str) -> str:
    """Stand-in for ``add_single_file``: one registry row per identity."""
    data = path.read_bytes()
    store = registry(kb_dir)
    for meta in list(store.all_entries().values()):
        if meta.get("path") == identity:
            store.remove_by_doc_name(str(meta["doc_name"]))
    digest = hashlib.sha256(identity.encode() + data).hexdigest()
    row = {"path": identity, "doc_name": quote(identity, safe=""), "name": path.name}
    store.add(digest, {**row, "text": data.decode("utf-8")})
    return "added"


def remove_document(kb_dir: Path, doc_id: str) -> str:
    store = registry(kb_dir)
    for meta in store.all_entries().values():
        if doc_id in (meta["doc_name"], meta["path"]):
            store.remove_by_doc_name(str(meta["doc_name"]))
    return "removed"
