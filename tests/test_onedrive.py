"""OneDrive binding and sync. No live Microsoft account."""

from __future__ import annotations

import json
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from openkb.connectors.backend import ProviderError, RemoteObject, TransientError
from openkb.connectors.credentials import ONEDRIVE_REFRESH_TOKEN
from openkb.connectors.model import parse_onedrive_binding, parse_onedrive_path
from openkb.connectors.oauth import LOOPBACK_PORT, AuthRejected
from openkb.connectors.onedrive import (
    GRAPH_ROOT,
    LOOPBACK_HOST,
    ONEDRIVE_AUTHORITY,
    ONEDRIVE_GRAPH_SCOPE,
    ONEDRIVE_REDIRECT_URI,
    OneDriveBackend,
    _GraphClient,
    _load_msal,
    _StripAuthOnCrossHost,
    access_token_for,
    download_graph_file,
    prepare_onedrive_binding,
)
from openkb.connectors.sync import sync_bindings
from openkb.locks import kb_ingest_lock_held


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    (kb / "raw").mkdir()
    return kb


def _isolate(monkeypatch, tmp_path: Path) -> None:
    global_dir = tmp_path / "global-config"
    global_dir.mkdir(exist_ok=True)
    monkeypatch.setattr("openkb.connectors.credentials.GLOBAL_CONFIG_DIR", global_dir)
    for key in (
        "OPENKB_ONEDRIVE_CLIENT_ID",
        "OPENKB_ONEDRIVE_CLIENT_SECRET",
        "OPENKB_ONEDRIVE_REFRESH_TOKEN",
        "OPENKB_S3_ACCESS_KEY_ID",
        "OPENKB_S3_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def _client_env(kb: Path, refresh: str = "") -> None:
    lines = "OPENKB_ONEDRIVE_CLIENT_ID=client\nOPENKB_ONEDRIVE_CLIENT_SECRET=secret\n"
    if refresh:
        lines += f"OPENKB_ONEDRIVE_REFRESH_TOKEN={refresh}\n"
    (kb / ".env").write_text(lines, encoding="utf-8")


def test_redirect_uri_uses_localhost_while_the_listener_stays_loopback():
    assert ONEDRIVE_REDIRECT_URI == "http://localhost:7567/callback"
    assert LOOPBACK_HOST == "127.0.0.1"
    assert LOOPBACK_PORT == 7567


def test_readme_documents_the_client_model_the_code_uses():
    """The README registration steps must describe the model the code implements (#174)."""
    readme = Path(__file__).resolve().parents[1] / "README.md"
    section = readme.read_text(encoding="utf-8").split("### OneDrive", 1)[1]
    # The code sends a client secret (msal.ConfidentialClientApplication), so
    # the registration cannot be the secret-less "Mobile and desktop" platform.
    assert "Mobile and desktop" not in section
    assert "client secret" in section.lower()
    assert ONEDRIVE_REDIRECT_URI in section


def test_path_rejects_root_and_parent_segments():
    assert parse_onedrive_path("Documents/Papers") == "Documents/Papers"
    for bad in ("", "/Documents", "Documents/../Papers", "Documents\\Papers", "Documents//Papers"):
        with pytest.raises(ValueError):
            parse_onedrive_path(bad)


def test_onedrive_module_does_not_import_drive():
    import openkb.connectors.onedrive as onedrive

    text = Path(onedrive.__file__).read_text(encoding="utf-8")
    assert "gdrive" not in text
    assert "connectors.gdrive" not in text


def test_download_strips_authorization_on_a_cross_host_redirect(tmp_path: Path):
    seen: dict[str, str | None] = {}

    class _File(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen["auth"] = self.headers.get("Authorization")
            body = b"pdf-bytes"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    class _Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{file_port}/file")
            self.end_headers()

        def log_message(self, fmt: str, *args: object) -> None:
            return

    file_server = HTTPServer(("127.0.0.1", 0), _File)
    file_port = int(file_server.server_address[1])
    redirect_server = HTTPServer(("127.0.0.1", 0), _Redirect)
    redirect_port = int(redirect_server.server_address[1])
    threads = [
        threading.Thread(target=file_server.serve_forever, daemon=True),
        threading.Thread(target=redirect_server.serve_forever, daemon=True),
    ]
    for thread in threads:
        thread.start()
    dest = tmp_path / "a.pdf"
    try:
        download_graph_file(
            f"http://127.0.0.1:{redirect_port}/start",
            "secret-token",
            dest,
        )
    finally:
        redirect_server.shutdown()
        file_server.shutdown()
        redirect_server.server_close()
        file_server.server_close()
    assert seen["auth"] is None
    assert dest.read_bytes() == b"pdf-bytes"


class _FakeResponse:
    """Stand-in for an urllib response that refuses an unbounded ``read()``."""

    def __init__(self, body: bytes, *, declared_length: str | None, allow_unbounded: bool) -> None:
        self._body = body
        self._allow_unbounded = allow_unbounded
        self._offset = 0
        self.read_sizes: list[int] = []
        self.headers = {"Content-Length": declared_length}

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            if not self._allow_unbounded:
                raise AssertionError("whole-body read: the download must stream in bounded chunks")
            size = len(self._body) - self._offset
        self.read_sizes.append(size)
        chunk = self._body[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _FakeOpener:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def open(self, request: object, timeout: float | None = None) -> _FakeResponse:
        return self._response


def _fake_download(monkeypatch, response: _FakeResponse) -> None:
    opener = _FakeOpener(response)
    monkeypatch.setattr("urllib.request.build_opener", lambda *_handlers: opener)


def test_download_streams_in_bounded_chunks(tmp_path: Path, monkeypatch):
    body = b"x" * 200_000
    response = _FakeResponse(body, declared_length=str(len(body)), allow_unbounded=False)
    _fake_download(monkeypatch, response)
    dest = tmp_path / "a.pdf"
    download_graph_file("http://noname099.xyz/content", "token", dest)
    assert dest.read_bytes() == body
    assert len(response.read_sizes) >= 2
    # Bounded reads only: one chunk is DOWNLOAD_CHUNK_BYTES (64 KiB), never a
    # whole-body read into RAM.
    assert all(0 < size <= 64 * 1024 for size in response.read_sizes)


def test_download_refuses_a_declared_length_over_the_cap_without_reading(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr("openkb.connectors.onedrive.MAX_DOWNLOAD_BYTES", 1024, raising=False)
    response = _FakeResponse(b"y" * 2048, declared_length="2048", allow_unbounded=True)
    _fake_download(monkeypatch, response)
    dest = tmp_path / "a.pdf"
    with pytest.raises(ProviderError, match="download cap"):
        download_graph_file("http://noname099.xyz/content", "token", dest)
    assert response.read_sizes == []
    assert not dest.exists()


def test_download_rejects_an_oversize_body_without_a_content_length(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("openkb.connectors.onedrive.MAX_DOWNLOAD_BYTES", 1024, raising=False)
    body = b"z" * 4096

    class _Stream(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Stream)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    dest = tmp_path / "a.pdf"
    try:
        with pytest.raises(ProviderError, match="download cap"):
            download_graph_file(f"http://127.0.0.1:{port}/file", "token", dest)
    finally:
        server.shutdown()
        server.server_close()
    assert not dest.exists()


def test_non_interactive_add_does_not_save(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    called: list[str] = []
    with pytest.raises(ProviderError, match="Sign-in is required"):
        prepare_onedrive_binding(
            kb,
            name="papers",
            path="Documents/Papers",
            non_interactive=True,
            sign_in_hook=lambda: called.append("opened") or "nope",
            refresh=lambda _token: ("access", None),
        )
    assert called == []
    assert not (kb / ".openkb" / "config.yaml").exists()


def test_rejected_refresh_signs_in_once(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb, refresh="old-token")
    calls: list[str] = []

    def refresh(token: str) -> tuple[str, str | None]:
        if token == "old-token":
            raise AuthRejected("rejected")
        return "access", None

    message = prepare_onedrive_binding(
        kb,
        name="papers",
        path="Documents/Papers",
        non_interactive=False,
        sign_in_hook=lambda: calls.append("opened") or "new-token",
        refresh=refresh,
    )
    assert "saved" in message
    assert calls == ["opened"]
    saved = (kb / ".env").read_text(encoding="utf-8")
    assert "OPENKB_ONEDRIVE_REFRESH_TOKEN=new-token" in saved
    assert "secret" not in (kb / ".openkb" / "config.yaml").read_text(encoding="utf-8")


def test_listing_uses_the_path_from_the_drive_root():
    class _Items:
        def list_children(self, folder_path: str) -> list[dict[str, object]]:
            if folder_path == "Documents/Papers":
                return [
                    {"name": "sub", "folder": True},
                    {"name": "a.txt", "folder": False},
                    {"name": "c.bin", "folder": False},
                ]
            return [{"name": "b.pdf", "folder": False}]

        def download(self, file_path: str, dest: Path) -> None:
            dest.write_text(file_path, encoding="utf-8")

    binding = parse_onedrive_binding(name="papers", path="Documents/Papers")
    backend = OneDriveBackend(binding, "access", client=_Items())  # type: ignore[arg-type]
    assert backend.list_objects() == [
        RemoteObject(
            "onedrive://Documents/Papers/sub/b.pdf",
            "b.pdf",
            "Documents/Papers/sub/b.pdf",
        ),
        RemoteObject(
            "onedrive://Documents/Papers/a.txt",
            "a.txt",
            "Documents/Papers/a.txt",
        ),
        RemoteObject(
            "onedrive://Documents/Papers/c.bin",
            "c.bin",
            "Documents/Papers/c.bin",
        ),
    ]


def test_sync_skips_unsupported_and_keeps_s3(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    (kb / ".env").write_text(
        (kb / ".env").read_text(encoding="utf-8")
        + "OPENKB_S3_ACCESS_KEY_ID=AKIA\nOPENKB_S3_SECRET_ACCESS_KEY=secret-s3\n",
        encoding="utf-8",
    )
    from openkb.connectors.model import parse_s3_binding
    from openkb.connectors.store import upsert_binding

    upsert_binding(
        kb, parse_s3_binding(name="bucket", region="us-east-1", bucket="acme", prefix="")
    )
    upsert_binding(kb, parse_onedrive_binding(name="papers", path="Documents/Papers"))
    monkeypatch.setattr(
        "openkb.connectors.onedrive.access_token_for",
        lambda *_args, **_kwargs: "access-token",
    )

    class _Files:
        def list_objects(self) -> list[RemoteObject]:
            return [
                RemoteObject("onedrive://Documents/Papers/a.txt", "a.txt", "a"),
                RemoteObject("onedrive://Documents/Papers/c.bin", "c.bin", "c"),
            ]

        def download(self, obj: RemoteObject, dest: Path) -> None:
            dest.write_text(obj.locator, encoding="utf-8")
            assert not kb_ingest_lock_held(kb / ".openkb")

    class _Empty:
        def list_objects(self) -> list[RemoteObject]:
            return []

        def download(self, obj: RemoteObject, dest: Path) -> None:
            dest.write_bytes(b"")

    outcome = sync_bindings(
        kb,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda binding, access, secret: _Empty(),
        onedrive_backend_for=lambda binding, token: _Files(),
    )
    by_name = {item.name: item for item in outcome.reports}
    assert by_name["bucket"].ok
    assert by_name["papers"].added == 1
    assert by_name["papers"].skipped == 1


def test_sign_in_failure_does_not_stop_s3(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    (kb / ".env").write_text(
        (kb / ".env").read_text(encoding="utf-8")
        + "OPENKB_S3_ACCESS_KEY_ID=AKIA\nOPENKB_S3_SECRET_ACCESS_KEY=secret-s3\n",
        encoding="utf-8",
    )
    from openkb.connectors.model import parse_s3_binding
    from openkb.connectors.store import upsert_binding

    upsert_binding(
        kb, parse_s3_binding(name="bucket", region="us-east-1", bucket="acme", prefix="")
    )
    upsert_binding(kb, parse_onedrive_binding(name="papers", path="Documents/Papers"))

    class _Empty:
        def list_objects(self) -> list[RemoteObject]:
            return []

        def download(self, obj: RemoteObject, dest: Path) -> None:
            dest.write_bytes(b"")

    def fail() -> str:
        raise ProviderError("browser closed")

    outcome = sync_bindings(
        kb,
        sign_in=fail,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda binding, access, secret: _Empty(),
    )
    by_name = {item.name: item for item in outcome.reports}
    assert by_name["bucket"].ok
    assert "browser closed" in (by_name["papers"].error or "")


def test_refresh_gives_up_after_three_transient_failures(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb, refresh="refresh-1")
    calls = {"n": 0}

    def refresh(_token: str) -> tuple[str, str | None]:
        calls["n"] += 1
        raise TransientError("HTTP 503")

    with pytest.raises(ProviderError, match="503"):
        access_token_for(kb, non_interactive=True, refresh=refresh)
    assert calls["n"] == 3


def test_missing_msal_names_the_extra(monkeypatch):
    """Always assert the extras hint, with or without msal installed
    (Refs #212): ``None`` in ``sys.modules`` blocks the import everywhere."""
    monkeypatch.setitem(sys.modules, "msal", None)
    with pytest.raises(ProviderError, match=r"openkb\[onedrive\]"):
        _load_msal()


def test_msal_app_is_built_from_the_stored_refresh_token(tmp_path, monkeypatch):
    """Refs #212: the real ``_default_refresh`` path constructs the msal
    ``ConfidentialClientApplication`` with the bound credentials and the
    Graph scope, then saves a rotated refresh token to the KB env."""
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb, refresh="refresh-1")
    monkeypatch.delenv("OPENKB_ONEDRIVE_REFRESH_TOKEN", raising=False)
    calls: dict = {}

    class _App:
        def acquire_token_by_refresh_token(self, refresh_token, scopes=None):
            calls["acquire"] = (refresh_token, scopes)
            return {"access_token": "access-1", "refresh_token": "refresh-2"}

    def app_factory(client_id, **kwargs):
        calls["app"] = (client_id, dict(kwargs))
        return _App()

    stub = types.ModuleType("msal")
    stub.ConfidentialClientApplication = app_factory
    monkeypatch.setitem(sys.modules, "msal", stub)

    assert access_token_for(kb, non_interactive=True) == "access-1"
    client_id, kwargs = calls["app"]
    assert client_id == "client"
    assert kwargs.get("authority") == ONEDRIVE_AUTHORITY
    assert kwargs.get("client_credential") == "secret"
    assert calls["acquire"] == ("refresh-1", [ONEDRIVE_GRAPH_SCOPE])
    saved = (kb / ".env").read_text(encoding="utf-8")
    expected = ONEDRIVE_REFRESH_TOKEN + chr(61) + "refresh-" + "2"
    assert expected in saved


def test_graph_stub_sdk_constructs_lists_and_downloads(tmp_path, monkeypatch):
    """Refs #212: ``OneDriveBackend`` built with NO injected client — the real
    ``_GraphClient`` follows ``@odata.nextLink`` pagination, recurses into
    folders and downloads to ``dest`` through the urllib seam (msal stubbed)."""
    monkeypatch.setitem(sys.modules, "msal", types.ModuleType("msal"))
    seen: list = []
    pages = {
        f"{GRAPH_ROOT}Documents/Papers:/children?$select=id,name,folder,file": {
            "value": [{"name": "sub", "folder": {}}, {"name": "a.txt", "file": {}}],
            "@odata.nextLink": "https://example.invalid/next-page",
        },
        "https://example.invalid/next-page": {"value": [{"name": "c.bin", "file": {}}]},
        f"{GRAPH_ROOT}Documents/Papers/sub:/children?$select=id,name,folder,file": {
            "value": [{"name": "b.pdf", "file": {}}]
        },
    }

    class _JsonResponse:
        def __init__(self, payload) -> None:
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(self._payload).encode("utf-8")

    def fake_urlopen(request, timeout=None):
        seen.append((request.full_url, request.get_header("Authorization")))
        return _JsonResponse(pages[request.full_url])

    class _BytesResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"pdf-bytes"

    class _Opener:
        def open(self, request, timeout=None):
            seen.append((request.full_url, request.get_header("Authorization")))
            return _BytesResponse()

    opener_handlers: list = []

    def fake_build_opener(*handlers):
        opener_handlers.extend(handlers)
        return _Opener()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)

    binding = parse_onedrive_binding(name="papers", path="Documents/Papers")
    backend = OneDriveBackend(binding, "access-token")
    found = backend.list_objects()
    assert [item.identity for item in found] == [
        "onedrive://Documents/Papers/sub/b.pdf",
        "onedrive://Documents/Papers/a.txt",
        "onedrive://Documents/Papers/c.bin",
    ]
    assert seen[0][0].endswith("Documents/Papers:/children?$select=id,name,folder,file")
    assert seen[0][1] == "Bearer access-token"
    assert seen[1][0] == "https://example.invalid/next-page"
    assert seen[2][0].endswith("Documents/Papers/sub:/children?$select=id,name,folder,file")

    out = tmp_path / "a.txt"
    backend.download(found[1], out)
    assert out.read_bytes() == b"pdf-bytes"
    assert opener_handlers == [_StripAuthOnCrossHost]
    assert seen[3][0].endswith("Documents/Papers/a.txt:/content")
    assert seen[3][1] == "Bearer access-token"


def test_graph_stub_sdk_translates_errors(tmp_path, monkeypatch):
    """Refs #212: 429/5xx and timeout-ish failures become ``TransientError``;
    everything else becomes ``ProviderError`` on the real Graph paths."""
    monkeypatch.setitem(sys.modules, "msal", types.ModuleType("msal"))
    boom: list = []

    def fake_urlopen(request, timeout=None):
        raise boom[0]

    def fake_build_opener(*handlers):
        class _Opener:
            def open(self, request, timeout=None):
                raise boom[0]

        return _Opener()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    binding = parse_onedrive_binding(name="papers", path="Documents/Papers")
    backend = OneDriveBackend(binding, "access-token")

    class _ReadTimeout(Exception):
        pass

    class _SSLFailure(Exception):
        pass

    list_cases = [
        (urllib.error.HTTPError("u", 429, "rate", None, None), TransientError, "HTTP 429"),
        (urllib.error.HTTPError("u", 503, "busy", None, None), TransientError, "HTTP 503"),
        (urllib.error.URLError("down"), TransientError, "could not be reached"),
        (urllib.error.HTTPError("u", 404, "gone", None, None), ProviderError, "OneDrive error"),
    ]
    for exc, expected, match in list_cases:
        boom[:] = [exc]
        with pytest.raises(expected, match=match):
            backend.list_objects()

    obj = RemoteObject("onedrive://Documents/Papers/a.txt", "a.txt", "Documents/Papers/a.txt")
    out = tmp_path / "a.txt"
    download_cases = [
        (_ReadTimeout(), TransientError, "transient error"),
        (_SSLFailure(), ProviderError, "OneDrive error"),
    ]
    for exc, expected, match in download_cases:
        boom[:] = [exc]
        with pytest.raises(expected, match=match):
            backend.download(obj, out)


def test_cli_and_api_do_not_open_a_browser(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from fastapi.testclient import TestClient

    from openkb.api import create_app
    from openkb.cli import cli

    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    monkeypatch.chdir(kb)
    result = CliRunner().invoke(
        cli,
        [
            "source",
            "add",
            "onedrive",
            "--name",
            "papers",
            "--path",
            "Documents/Papers",
            "--non-interactive",
        ],
    )
    assert result.exit_code != 0
    assert "Sign-in is required" in result.output
    assert not (kb / ".openkb" / "config.yaml").exists()

    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: kb)
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    response = TestClient(create_app(), base_url="http://localhost").post(
        "/api/v1/connectors",
        headers={"Authorization": "Bearer secret"},
        json={
            "kb": "demo",
            "name": "papers",
            "provider": "onedrive",
            "path": "Documents/Papers",
        },
    )
    assert response.status_code == 400
    assert "Sign-in is required" in response.text
    assert not (kb / ".openkb" / "config.yaml").exists()


# ---------------------------------------------------------------------------
# #206 sync correctness: version tokens and token renewal
# ---------------------------------------------------------------------------


def test_walk_carries_the_etag_as_the_version():
    class _Files:
        def list_children(self, folder_path: str):
            return [{"name": "a.txt", "folder": False, "version": "etag-7"}]

        def download(self, file_path: str, dest: Path) -> None:  # pragma: no cover
            raise AssertionError("no download expected")

    backend = OneDriveBackend(
        parse_onedrive_binding(name="papers", path="Documents/Papers"),
        "access",
        client=_Files(),  # type: ignore[arg-type]
    )
    [obj] = backend.list_objects()
    assert obj.version == "etag-7"


def test_graph_client_maps_the_etag_to_the_version(monkeypatch):
    monkeypatch.setattr("openkb.connectors.onedrive._load_msal", lambda: object())
    monkeypatch.setattr(
        "openkb.connectors.onedrive._request_json",
        lambda url, token: {"value": [{"name": "a.txt", "file": {}, "eTag": "etag-7"}]},
    )
    client = _GraphClient("access")
    assert client.list_children("Documents/Papers") == [
        {"name": "a.txt", "folder": False, "version": "etag-7"}
    ]


def test_expired_access_token_is_renewed_and_the_download_retried(tmp_path):
    from openkb.connectors.backend import AuthExpired

    built: list[str] = []

    class _Files:
        def __init__(self, token: str) -> None:
            self._token = token
            built.append(token)

        def list_children(self, folder_path: str):
            return [{"name": "a.txt", "folder": False}]

        def download(self, file_path: str, dest: Path) -> None:
            if self._token == "access-1":
                raise AuthExpired("token expired")
            dest.write_text("content", encoding="utf-8")

    backend = OneDriveBackend(
        parse_onedrive_binding(name="papers", path="Documents/Papers"),
        "access-1",
        client=lambda token: _Files(token),  # type: ignore[arg-type]
        token_fn=lambda: "fresh-1",
    )
    obj = backend.list_objects()[0]
    out = tmp_path / "a.txt"
    backend.download(obj, out)
    assert out.read_text(encoding="utf-8") == "content"
    assert built == ["access-1", "fresh-1"]
