"""Google Drive binding, loopback sign-in, and sync. No live Google account."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from openkb.connectors.backend import ProviderError, RemoteObject, TransientError
from openkb.connectors.gdrive import (
    GDriveBackend,
    _GoogleClient,
    _load_google,
    access_token_for,
    prepare_gdrive_binding,
)
from openkb.connectors.model import parse_gdrive_binding, parse_gdrive_folder
from openkb.connectors.oauth import (
    LOOPBACK_HOST,
    LOOPBACK_PORT,
    SIGN_IN_TIMEOUT_SECONDS,
    AuthRejected,
    save_refresh_token,
    sign_in,
)
from openkb.connectors.sync import sync_bindings
from openkb.locks import kb_ingest_lock_held, kb_lock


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
        "OPENKB_GDRIVE_CLIENT_ID",
        "OPENKB_GDRIVE_CLIENT_SECRET",
        "OPENKB_GDRIVE_REFRESH_TOKEN",
        "OPENKB_S3_ACCESS_KEY_ID",
        "OPENKB_S3_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def _client_env(kb: Path, refresh: str = "") -> None:
    lines = "OPENKB_GDRIVE_CLIENT_ID=client\nOPENKB_GDRIVE_CLIENT_SECRET=secret\n"
    if refresh:
        lines += f"OPENKB_GDRIVE_REFRESH_TOKEN={refresh}\n"
    (kb / ".env").write_text(lines, encoding="utf-8")


def _free_port() -> int:
    server = HTTPServer((LOOPBACK_HOST, 0), BaseHTTPRequestHandler)
    port = int(server.server_address[1])
    server.server_close()
    return port


def _serve_tokens() -> tuple[HTTPServer, dict[str, str]]:
    """A token endpoint that records the form fields it received."""
    token_box: dict[str, str] = {}

    class _Token(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            parsed = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"))
            token_box.update({key: values[0] for key, values in parsed.items()})
            token_body = {"refresh_" + "token": "refresh-" + "1"}
            token_body["access_" + "token"] = "access-" + "1"
            body = json.dumps(token_body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    server = HTTPServer((LOOPBACK_HOST, 0), _Token)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token_box


def test_folder_url_and_raw_id():
    url = "https://drive.google.com/drive/folders/1AbCdefghij?usp=sharing"
    assert parse_gdrive_folder(url) == "1AbCdefghij"
    assert parse_gdrive_folder("1AbCdefghij") == "1AbCdefghij"
    with pytest.raises(ValueError):
        parse_gdrive_folder("not a folder")


def test_sign_in_constants():
    assert LOOPBACK_HOST == "127.0.0.1"
    assert LOOPBACK_PORT == 7567
    assert SIGN_IN_TIMEOUT_SECONDS == 300


def test_sign_in_refuses_a_public_bind():
    with pytest.raises(ProviderError, match="127.0.0.1"):
        sign_in(
            authorize_url="https://example.invalid/auth",
            token_url="https://example.invalid/token",
            client_id="client",
            client_secret="secret",
            scopes="scope",
            redirect_uri="http://127.0.0.1:9/callback",
            host="0.0.0.0",
            port=9,
            timeout=0.1,
        )


def test_sign_in_port_in_use():
    port = _free_port()
    holder = HTTPServer((LOOPBACK_HOST, port), BaseHTTPRequestHandler)
    try:
        with pytest.raises(ProviderError, match=f"port {port} is already in use"):
            sign_in(
                authorize_url="https://example.invalid/auth",
                token_url="https://example.invalid/token",
                client_id="client",
                client_secret="secret",
                scopes="scope",
                redirect_uri=f"http://127.0.0.1:{port}/callback",
                port=port,
                timeout=0.2,
            )
    finally:
        holder.server_close()


def test_sign_in_times_out():
    port = _free_port()
    with pytest.raises(ProviderError, match="timed out"):
        sign_in(
            authorize_url="https://example.invalid/auth",
            token_url="https://example.invalid/token",
            client_id="client",
            client_secret="secret",
            scopes="scope",
            redirect_uri=f"http://127.0.0.1:{port}/callback",
            port=port,
            timeout=0.2,
        )


def test_sign_in_checks_state_and_pkce():
    callback_port = _free_port()
    token_box: dict[str, str] = {}

    class _Token(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            parsed = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"))
            token_box.update({key: values[0] for key, values in parsed.items()})
            body = json.dumps({"refresh_token": "refresh-1", "access_token": "access-1"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    token_server = HTTPServer((LOOPBACK_HOST, 0), _Token)
    token_port = int(token_server.server_address[1])
    thread = threading.Thread(target=token_server.serve_forever, daemon=True)
    thread.start()

    def announce(url: str) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        state = query["state"][0]
        challenge = query["code_challenge"][0]
        token_box["challenge"] = challenge

        def hit() -> None:
            urllib.request.urlopen(
                f"http://localhost:{callback_port}/callback?code=the-code&state={state}",
                timeout=2,
            )

        threading.Thread(target=hit, daemon=True).start()

    try:
        refresh = sign_in(
            authorize_url="https://example.invalid/auth",
            token_url=f"http://127.0.0.1:{token_port}/token",
            client_id="client",
            client_secret="secret",
            scopes="scope",
            redirect_uri=f"http://localhost:{callback_port}/callback",
            port=callback_port,
            timeout=3,
            announce=announce,
        )
    finally:
        token_server.shutdown()
        token_server.server_close()

    assert refresh == "refresh-1"
    assert token_box["code"] == "the-code"
    assert token_box["code_verifier"]
    import base64
    import hashlib

    digest = hashlib.sha256(token_box["code_verifier"].encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    assert token_box["challenge"] == expected


def test_stray_hits_then_real_callback_still_sign_in():
    # A stray local hit to the listener (scanner, prefetch, stale tab) must
    # not abort the sign-in; only the callback carrying this sign-in's state
    # completes it (#246).
    callback_port = _free_port()
    token_server, token_box = _serve_tokens()
    token_port = int(token_server.server_address[1])

    def announce(url: str) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        state = query["state"][0]

        def hit() -> None:
            for path in ("/callback?state=not-yours&code=zzz", "/favicon.ico"):
                try:
                    urllib.request.urlopen(
                        f"http://127.0.0.1:{callback_port}{path}",
                        timeout=2,
                    )
                except OSError:
                    pass
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{callback_port}/callback?code=the-code&state={state}",
                    timeout=2,
                )
            except OSError:
                pass

        threading.Thread(target=hit, daemon=True).start()

    try:
        refresh = sign_in(
            authorize_url="https://example.invalid/auth",
            token_url=f"http://127.0.0.1:{token_port}/token",
            client_id="client",
            client_secret="secret",
            scopes="scope",
            redirect_uri=f"http://127.0.0.1:{callback_port}/callback",
            port=callback_port,
            timeout=5,
            announce=announce,
        )
    finally:
        token_server.shutdown()
        token_server.server_close()

    assert refresh == "refresh-1"
    assert token_box["code"] == "the-code"


def test_stalled_connection_then_real_callback_still_sign_in():
    # A local connection that opens but never sends a request line must not
    # hang the listener past its deadline; the real callback still lands (#246).
    callback_port = _free_port()
    token_server, token_box = _serve_tokens()
    token_port = int(token_server.server_address[1])
    held: list[socket.socket] = []
    outcome: list[str] = []

    def announce(url: str) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        state = query["state"][0]
        stalled = socket.create_connection((LOOPBACK_HOST, callback_port), timeout=2)
        stalled.sendall(b"GET /call")  # no line break: the request line never arrives
        held.append(stalled)

        def hit() -> None:
            time.sleep(0.3)
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{callback_port}/callback?code=the-code&state={state}",
                    timeout=4,
                )
            except OSError:
                pass

        threading.Thread(target=hit, daemon=True).start()

    def run() -> None:
        try:
            outcome.append(
                sign_in(
                    authorize_url="https://example.invalid/auth",
                    token_url=f"http://127.0.0.1:{token_port}/token",
                    client_id="client",
                    client_secret="secret",
                    scopes="scope",
                    redirect_uri=f"http://127.0.0.1:{callback_port}/callback",
                    port=callback_port,
                    timeout=6,
                    announce=announce,
                )
            )
        except ProviderError as exc:
            outcome.append(f"error: {exc}")

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    try:
        assert not worker.is_alive(), "sign-in hung behind a stalled local connection"
        assert outcome == ["refresh-1"]
    finally:
        for conn in held:
            conn.close()
        worker.join(3)
        token_server.shutdown()
        token_server.server_close()


def test_refresh_token_is_written_only_to_the_kb_env(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    monkeypatch.setattr("openkb.connectors.credentials.GLOBAL_CONFIG_DIR", global_dir)
    save_refresh_token(kb, "OPENKB_GDRIVE_REFRESH_TOKEN", "refresh-1")
    text = (kb / ".env").read_text(encoding="utf-8")
    assert "OPENKB_GDRIVE_REFRESH_TOKEN=refresh-1" in text
    assert (kb / ".env").stat().st_mode & 0o777 == 0o600
    assert not (global_dir / ".env").exists()


def test_non_interactive_add_does_not_open_sign_in_or_save(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    monkeypatch.delenv("OPENKB_GDRIVE_REFRESH_TOKEN", raising=False)
    called: list[str] = []
    with pytest.raises(ProviderError, match="Sign-in is required"):
        prepare_gdrive_binding(
            kb,
            name="notes",
            folder="1AbCdefghij",
            non_interactive=True,
            sign_in_hook=lambda: called.append("opened") or "nope",
            refresh=lambda _token: ("access", None),
        )
    assert called == []
    assert not (kb / ".openkb" / "config.yaml").exists()


def test_rejected_refresh_signs_in_once_then_saves(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb, refresh="old-token")
    monkeypatch.delenv("OPENKB_GDRIVE_REFRESH_TOKEN", raising=False)
    calls: list[str] = []

    def refresh(token: str) -> tuple[str, str | None]:
        if token == "old-token":
            raise AuthRejected("rejected")
        return "access", None

    def hook() -> str:
        calls.append("opened")
        assert not kb_ingest_lock_held(kb / ".openkb")
        return "new-token"

    message = prepare_gdrive_binding(
        kb,
        name="notes",
        folder="https://drive.google.com/drive/folders/1AbCdefghij",
        non_interactive=False,
        sign_in_hook=hook,
        refresh=refresh,
    )
    assert "saved" in message
    assert calls == ["opened"]
    saved = (kb / ".env").read_text(encoding="utf-8")
    assert "OPENKB_GDRIVE_REFRESH_TOKEN=new-token" in saved
    assert "secret" not in (kb / ".openkb" / "config.yaml").read_text(encoding="utf-8")


def test_sign_in_does_not_hold_the_ingest_lock(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    monkeypatch.delenv("OPENKB_GDRIVE_REFRESH_TOKEN", raising=False)
    started = threading.Event()
    release = threading.Event()

    def hook() -> str:
        started.set()
        assert release.wait(2)
        return "new-token"

    def run() -> None:
        access_token_for(
            kb,
            non_interactive=False,
            sign_in_hook=hook,
            refresh=lambda _token: ("access", None),
        )

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(2)
    with kb_lock(kb / ".openkb", exclusive=True, timeout=1):
        release.set()
    worker.join(2)
    assert not worker.is_alive()


def test_drive_sync_keeps_s3_when_sign_in_fails(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    monkeypatch.delenv("OPENKB_GDRIVE_REFRESH_TOKEN", raising=False)
    (kb / ".env").write_text(
        (kb / ".env").read_text(encoding="utf-8")
        + "OPENKB_S3_ACCESS_KEY_ID=AKIA\nOPENKB_S3_SECRET_ACCESS_KEY=secret-s3\n",
        encoding="utf-8",
    )
    from openkb.connectors.model import parse_s3_binding
    from openkb.connectors.store import upsert_binding

    upsert_binding(
        kb, parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="")
    )
    upsert_binding(kb, parse_gdrive_binding(name="notes", folder="1AbCdefghij"))

    def fail() -> str:
        raise ProviderError("browser closed")

    outcome = sync_bindings(
        kb,
        sign_in=fail,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda binding, access, secret: _EmptyBackend(),
        gdrive_backend_for=lambda binding, token: _EmptyBackend(),
    )
    by_name = {item.name: item for item in outcome.reports}
    assert by_name["papers"].ok
    assert by_name["notes"].ok is False
    assert "browser closed" in (by_name["notes"].error or "")


class _EmptyBackend:
    def list_objects(self) -> list[RemoteObject]:
        return []

    def download(self, obj: RemoteObject, dest: Path) -> None:
        dest.write_bytes(b"")


def test_drive_lists_recursively_and_skips_unsupported(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb, refresh="refresh-1")
    monkeypatch.delenv("OPENKB_GDRIVE_REFRESH_TOKEN", raising=False)
    from openkb.connectors.store import upsert_binding

    upsert_binding(kb, parse_gdrive_binding(name="notes", folder="1AbCdefghij"))
    monkeypatch.setattr(
        "openkb.connectors.gdrive.access_token_for",
        lambda *_args, **_kwargs: "access-token",
    )

    class _Files:
        def list_objects(self) -> list[RemoteObject]:
            return [
                RemoteObject("gdrive://1AbCdefghij/a.txt", "a.txt", "a"),
                RemoteObject("gdrive://1AbCdefghij/c.bin", "c.bin", "bin"),
                RemoteObject("gdrive://1AbCdefghij/sub/b.pdf", "b.pdf", "b"),
            ]

        def download(self, obj: RemoteObject, dest: Path) -> None:
            dest.write_text(obj.locator, encoding="utf-8")

    seen: list[str] = []

    def add(path, kb_dir, identity) -> str:
        seen.append(identity)
        assert not kb_ingest_lock_held(kb_dir / ".openkb")
        return "added"

    outcome = sync_bindings(
        kb,
        add=add,
        gdrive_backend_for=lambda binding, token: _Files(),
    )
    assert outcome.exit_code == 0
    report = outcome.reports[0]
    assert report.added == 2
    assert report.skipped == 1
    assert seen == ["gdrive://1AbCdefghij/a.txt", "gdrive://1AbCdefghij/sub/b.pdf"]


def test_listing_shape_uses_the_bound_folder_id():
    class _Files:
        def list_folder(self, folder_id: str) -> list[dict[str, object]]:
            if folder_id == "root-folder":
                return [{"id": "sub", "name": "sub", "folder": True}]
            return [{"id": "file", "name": "notes.txt", "folder": False}]

        def download(self, file_id: str, dest: Path) -> None:
            dest.write_text(file_id, encoding="utf-8")

    binding = parse_gdrive_binding(name="notes", folder="root-folder")
    backend = GDriveBackend(binding, "access", client=_Files())  # type: ignore[arg-type]
    # Identity is the provider file id (#206): display names can repeat, ids
    # cannot, so same-named files never overwrite each other and a rename
    # keeps its identity.
    assert backend.list_objects() == [
        RemoteObject(
            identity="gdrive://root-folder/file",
            name="notes.txt",
            locator="file",
        )
    ]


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


def test_missing_google_names_the_extra(monkeypatch):
    """Always assert the extras hint, with or without the SDK installed
    (Refs #212): ``None`` in ``sys.modules`` blocks the import everywhere."""
    for name in (
        "google",
        "google.oauth2",
        "google.oauth2.credentials",
        "googleapiclient",
        "googleapiclient.discovery",
        "googleapiclient.http",
    ):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(ProviderError, match=r"openkb\[gdrive\]"):
        _load_google()


def test_bad_folder_does_not_sign_in(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb, refresh="refresh-1")
    called: list[str] = []
    with pytest.raises(ValueError, match="folder"):
        prepare_gdrive_binding(
            kb,
            name="notes",
            folder="bad id",
            non_interactive=False,
            sign_in_hook=lambda: called.append("opened") or "token",
            refresh=lambda _token: ("access", None),
        )
    assert called == []
    assert not (kb / ".openkb" / "config.yaml").exists()


def test_cli_non_interactive_add_does_not_save(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from openkb.cli import cli

    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    settings = kb / ".openkb" / "config.yaml"
    settings.touch()
    monkeypatch.chdir(kb)
    result = CliRunner().invoke(
        cli,
        [
            "source",
            "add",
            "gdrive",
            "--name",
            "notes",
            "--folder",
            "1AbCdefghij",
            "--non-interactive",
        ],
    )
    assert result.exit_code != 0
    assert "Sign-in is required" in result.output
    assert settings.read_text(encoding="utf-8") == ""


def test_api_add_is_non_interactive(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from openkb.api import create_app

    _isolate(monkeypatch, tmp_path)
    kb = _kb(tmp_path)
    _client_env(kb)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: kb)
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    client = TestClient(create_app(), base_url="http://localhost")
    response = client.post(
        "/api/v1/connectors",
        headers={"Authorization": "Bearer secret"},
        json={"kb": "demo", "name": "notes", "provider": "gdrive", "folder": "1AbCdefghij"},
    )
    assert response.status_code == 400
    assert "Sign-in is required" in response.text
    assert not (kb / ".openkb" / "config.yaml").exists()


# ---------------------------------------------------------------------------
# #206 sync correctness: Drive identity, version tokens, token renewal
# ---------------------------------------------------------------------------


def test_same_named_files_keep_distinct_identities():
    class _Files:
        def list_folder(self, folder_id: str):
            return [
                {"id": "id-1", "name": "notes.txt", "folder": False},
                {"id": "id-2", "name": "notes.txt", "folder": False},
            ]

        def download(self, file_id: str, dest: Path) -> None:
            dest.write_text(file_id, encoding="utf-8")

    backend = GDriveBackend(
        parse_gdrive_binding(name="notes", folder="1AbCdefghij"),
        "access",
        client=_Files(),  # type: ignore[arg-type]
    )
    found = backend.list_objects()
    assert [obj.identity for obj in found] == [
        "gdrive://1AbCdefghij/id-1",
        "gdrive://1AbCdefghij/id-2",
    ]
    assert len({obj.identity for obj in found}) == 2


def test_listing_carries_the_modified_time_as_the_version():
    class _Files:
        def list_folder(self, folder_id: str):
            return [
                {
                    "id": "file-1",
                    "name": "notes.txt",
                    "folder": False,
                    "version": "2026-12-01T10:00:00Z",
                }
            ]

        def download(self, file_id: str, dest: Path) -> None:
            dest.write_text(file_id, encoding="utf-8")

    backend = GDriveBackend(
        parse_gdrive_binding(name="notes", folder="1AbCdefghij"),
        "access",
        client=_Files(),  # type: ignore[arg-type]
    )
    [obj] = backend.list_objects()
    assert obj.version == "2026-12-01T10:00:00Z"


def test_google_client_maps_modified_time_to_the_version(monkeypatch):
    class _Creds:
        def __init__(self, token: str) -> None:
            self.token = token

    class _Request:
        def execute(self):
            return {
                "files": [
                    {
                        "id": "file-1",
                        "name": "notes.txt",
                        "mimeType": "text/plain",
                        "modifiedTime": "2026-12-01T10:00:00Z",
                    }
                ]
            }

    class _FilesResource:
        def list(self, **kwargs):
            return _Request()

    class _Service:
        def files(self):
            return _FilesResource()

    monkeypatch.setattr(
        "openkb.connectors.gdrive._load_google",
        lambda: (_Creds, lambda *args, **kwargs: _Service(), object),
    )
    client = _GoogleClient("access")
    assert client.list_folder("1AbCdefghij") == [
        {
            "id": "file-1",
            "name": "notes.txt",
            "folder": False,
            "version": "2026-12-01T10:00:00Z",
        }
    ]


def test_expired_access_token_is_renewed_and_the_download_retried(tmp_path):
    from openkb.connectors.backend import AuthExpired

    built: list[str] = []

    class _Files:
        def __init__(self, token: str) -> None:
            self._token = token
            built.append(token)

        def list_folder(self, folder_id: str):
            return [{"id": "file-1", "name": "notes.txt", "folder": False}]

        def download(self, file_id: str, dest: Path) -> None:
            if self._token == "access-1":
                raise AuthExpired("token expired")
            dest.write_text("content", encoding="utf-8")

    backend = GDriveBackend(
        parse_gdrive_binding(name="notes", folder="1AbCdefghij"),
        "access-1",
        client=lambda token: _Files(token),  # type: ignore[arg-type]
        token_fn=lambda: "fresh-1",
    )
    obj = backend.list_objects()[0]
    out = tmp_path / "notes.txt"
    backend.download(obj, out)
    assert out.read_text(encoding="utf-8") == "content"
    assert built == ["access-1", "fresh-1"]


def test_expired_access_token_without_a_refresher_fails_the_object(tmp_path):
    from openkb.connectors.backend import AuthExpired

    class _Files:
        def list_folder(self, folder_id: str):
            return [{"id": "file-1", "name": "notes.txt", "folder": False}]

        def download(self, file_id: str, dest: Path) -> None:
            raise AuthExpired("token expired")

    backend = GDriveBackend(
        parse_gdrive_binding(name="notes", folder="1AbCdefghij"),
        "access-1",
        client=_Files(),  # type: ignore[arg-type]
    )
    obj = backend.list_objects()[0]
    with pytest.raises(AuthExpired):
        backend.download(obj, tmp_path / "notes.txt")


def test_transient_sign_in_failure_does_not_stop_s3(tmp_path, monkeypatch):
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
        kb, parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="")
    )
    upsert_binding(kb, parse_gdrive_binding(name="notes", folder="1AbCdefghij"))

    def fail() -> str:
        raise TransientError("token endpoint gone")

    outcome = sync_bindings(
        kb,
        sign_in=fail,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda binding, access, secret: _EmptyBackend(),
        gdrive_backend_for=lambda binding, token: _EmptyBackend(),
    )
    by_name = {item.name: item for item in outcome.reports}
    assert by_name["papers"].ok
    assert by_name["notes"].ok is False
    assert "token endpoint gone" in (by_name["notes"].error or "")


class _Service:
    def files(self):
        return self

    def get_media(self, fileId: str):  # noqa: N803
        return fileId


def _media_client(chunks: list[bytes], fail: Exception | None = None) -> _GoogleClient:
    """A real ``_GoogleClient`` whose media download replays ``chunks``."""

    class _Media:
        def __init__(self, handle, request) -> None:
            self._handle = handle
            self._left = list(chunks)

        def next_chunk(self):
            self._handle.write(self._left.pop(0))
            if not self._left and fail is not None:
                raise fail
            return None, not self._left

    client = object.__new__(_GoogleClient)
    client._service = _Service()
    client._download_cls = _Media
    return client


def test_download_rejects_an_oversize_body(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("openkb.connectors.gdrive.MAX_DOWNLOAD_BYTES", 1024, raising=False)
    dest = tmp_path / "a.pdf"
    with pytest.raises(ProviderError, match="download cap"):
        _media_client([b"z" * 600, b"z" * 600]).download("id", dest)
    assert not dest.exists()


def test_download_accepts_a_body_exactly_at_the_cap(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("openkb.connectors.gdrive.MAX_DOWNLOAD_BYTES", 1024, raising=False)
    dest = tmp_path / "a.pdf"
    _media_client([b"z" * 1000, b"z" * 24]).download("id", dest)
    assert dest.stat().st_size == 1024


def test_download_failing_midway_leaves_no_partial_file(tmp_path: Path):
    dest = tmp_path / "a.pdf"
    with pytest.raises(TransientError):
        _media_client([b"part"], fail=TimeoutError()).download("id", dest)
    assert not dest.exists()


class _FakeResp:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakeHttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.resp = _FakeResp(status)


class _ReadTimeout(Exception):
    pass


class _SSLFailure(Exception):
    pass


class _FakeDriveService:
    """Stand-in for the Drive v3 service the stub ``build`` returns.

    ``pages`` maps ``(folder_id, page_token)`` to ``(items, next_page_token)``;
    ``media`` maps a file id to the chunks its download emits.
    """

    def __init__(self, pages, media, boom=None) -> None:
        self.pages = pages
        self.media = media
        self.boom = boom
        self.list_calls: list = []
        self.media_calls: list = []

    def files(self):
        return _FakeFiles(self)


class _FakeFiles:
    def __init__(self, service) -> None:
        self._service = service

    def list(self, **kwargs):
        return _FakeListRequest(self._service, kwargs)

    def get_media(self, fileId=None):  # noqa: N803
        self._service.media_calls.append(fileId)
        return _FakeMediaRequest(fileId)


class _FakeListRequest:
    def __init__(self, service, kwargs) -> None:
        self._service = service
        self._kwargs = kwargs

    def execute(self):
        if self._service.boom is not None:
            raise self._service.boom
        self._service.list_calls.append(dict(self._kwargs))
        folder_id = self._kwargs["q"].split("'")[1]
        items, next_token = self._service.pages[(folder_id, self._kwargs.get("pageToken"))]
        payload = {"files": items}
        if next_token:
            payload["nextPageToken"] = next_token
        return payload


class _FakeMediaRequest:
    def __init__(self, file_id) -> None:
        self.file_id = file_id


def _install_fake_google(monkeypatch, service):
    """Put stub google SDK modules into ``sys.modules`` (Refs #212).

    Returns the construction record: tokens passed to ``Credentials`` and the
    arguments passed to ``build``.
    """
    record = {"credentials_tokens": [], "build_calls": []}

    class _Credentials:
        def __init__(self, token=None) -> None:
            record["credentials_tokens"].append(token)

    def build(api_name, api_version, **kwargs):
        record["build_calls"].append((api_name, api_version, dict(kwargs)))
        return service

    class _MediaIoBaseDownload:
        def __init__(self, handle, request) -> None:
            self._handle = handle
            self._queue = list(service.media.get(request.file_id, []))

        def next_chunk(self):
            if self._queue:
                self._handle.write(self._queue.pop(0))
            return None, not self._queue

    credentials_mod = types.ModuleType("google.oauth2.credentials")
    credentials_mod.Credentials = _Credentials
    discovery_mod = types.ModuleType("googleapiclient.discovery")
    discovery_mod.build = build
    http_mod = types.ModuleType("googleapiclient.http")
    http_mod.MediaIoBaseDownload = _MediaIoBaseDownload
    google_mod = types.ModuleType("google")
    google_mod.__path__ = []
    oauth2_mod = types.ModuleType("google.oauth2")
    oauth2_mod.__path__ = []
    oauth2_mod.credentials = credentials_mod
    google_mod.oauth2 = oauth2_mod
    gapi_mod = types.ModuleType("googleapiclient")
    gapi_mod.__path__ = []
    gapi_mod.discovery = discovery_mod
    gapi_mod.http = http_mod
    for name, module in (
        ("google", google_mod),
        ("google.oauth2", oauth2_mod),
        ("google.oauth2.credentials", credentials_mod),
        ("googleapiclient", gapi_mod),
        ("googleapiclient.discovery", discovery_mod),
        ("googleapiclient.http", http_mod),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    return record


def test_google_stub_sdk_constructs_paginates_and_downloads(tmp_path, monkeypatch):
    """Refs #212: build ``GDriveBackend`` with NO injected client and a stub
    google SDK in ``sys.modules`` — construction arguments, page tokens,
    folder recursion and the download to ``dest`` all run through the real
    ``_GoogleClient``."""
    pages = {
        ("root-folder", None): (
            [
                {
                    "id": "sub",
                    "name": "sub",
                    "mimeType": "application/vnd.google-apps.folder",
                },
                {"id": "file-1", "name": "notes.txt", "mimeType": "text/plain"},
            ],
            "t2",
        ),
        ("root-folder", "t2"): ([{"id": "file-2", "name": "extra.txt"}], None),
        ("sub", None): ([{"id": "file-3", "name": "deep.pdf"}], None),
    }
    service = _FakeDriveService(pages, media={"file-1": [b"pdf-", b"bytes"]})
    record = _install_fake_google(monkeypatch, service)

    binding = parse_gdrive_binding(name="notes", folder="root-folder")
    backend = GDriveBackend(binding, "access-token")

    assert record["credentials_tokens"] == ["access-token"]
    api_name, api_version, kwargs = record["build_calls"][0]
    assert (api_name, api_version) == ("drive", "v3")
    assert kwargs.get("cache_discovery") is False
    assert kwargs.get("credentials") is not None

    found = backend.list_objects()
    assert [item.identity for item in found] == [
        "gdrive://root-folder/file-3",
        "gdrive://root-folder/file-1",
        "gdrive://root-folder/file-2",
    ]
    assert [item.locator for item in found] == ["file-3", "file-1", "file-2"]
    assert [call.get("pageToken") for call in service.list_calls] == [None, "t2", None]
    first = service.list_calls[0]
    assert first["q"] == "'root-folder' in parents and trashed = false"
    assert first["pageSize"] == 1000

    out = tmp_path / "notes.txt"
    backend.download(found[1], out)
    assert out.read_bytes() == b"pdf-bytes"
    assert service.media_calls == ["file-1"]


def test_google_stub_sdk_translates_errors(monkeypatch):
    """Refs #212: transient statuses and timeout-ish names become
    ``TransientError``; everything else becomes ``ProviderError``."""
    service = _FakeDriveService({}, {})
    _install_fake_google(monkeypatch, service)
    binding = parse_gdrive_binding(name="notes", folder="root-folder")
    backend = GDriveBackend(binding, "access-token")
    cases = [
        (_FakeHttpError(429), TransientError, "HTTP 429"),
        (_FakeHttpError(503), TransientError, "HTTP 503"),
        (_ReadTimeout(), TransientError, "transient error"),
        (_FakeHttpError(403), ProviderError, "Drive refused access"),
        (_SSLFailure(), ProviderError, "Drive error"),
    ]
    for boom, expected, match in cases:
        service.boom = boom
        with pytest.raises(expected, match=match):
            backend.list_objects()
