"""Paging, waiting times and errors of the connectors (#1100, #1104)."""

from __future__ import annotations

import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from s3_test_server import add_document, make_kb, remove_document

from openkb.connectors import gdrive, oauth, onedrive, sync
from openkb.connectors.backend import (
    ProviderError,
    RemoteObject,
    TransientError,
    check_next_page,
)
from openkb.connectors.credentials import ONEDRIVE_REFRESH_TOKEN, resolve_connector_credential
from openkb.connectors.model import GDriveBinding, S3Binding
from openkb.connectors.state import read_state, state_path
from openkb.connectors.store import upsert_binding


class _Server:
    """Answers each path with a status, headers and a body; keeps what was asked."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, dict[str, str], object]] = {}
        self.asked: list[tuple[str, str | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                path = self.path.partition("?")[0]
                outer.asked.append((path, self.headers.get("Authorization")))
                status, headers, body = outer.answers[path]
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in {**headers, "Content-Length": str(len(data))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt: str, *args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"


@pytest.fixture
def server(monkeypatch):
    made = _Server()
    monkeypatch.setattr(onedrive, "_load_msal", lambda: None)
    monkeypatch.setattr(onedrive, "_children_url", lambda folder: f"{made.url}/first")
    yield made
    made.httpd.shutdown()
    made.httpd.server_close()


def _onedrive():
    return onedrive._GraphClient("token").list_children("Docs")


def _page(name: str, following: object = None) -> tuple[int, dict[str, str], object]:
    link = {} if following is None else {"@odata.nextLink": following}
    return 200, {}, {"value": [{"name": name}], **link}


def test_onedrive_reads_all_pages_and_stops_in_a_circle(server):
    server.answers = {"/first": _page("a", f"{server.url}/second"), "/second": _page("b")}
    assert [item["name"] for item in _onedrive()] == ["a", "b"]

    server.answers["/second"] = _page("b", f"{server.url}/second")
    with pytest.raises(ProviderError, match="has no end. Nothing was removed"):
        _onedrive()


@pytest.mark.parametrize("link", ["http://127.0.0.1:1/x", "https://graph.example.com/x", 5, "", {}])
def test_onedrive_sends_the_token_only_to_the_first_host(server, link):
    server.answers = {"/first": _page("a", link)}
    with pytest.raises(ProviderError, match="Nothing was removed"):
        _onedrive()


def test_a_redirect_of_a_listing_does_not_take_the_token_along(server):
    server.answers = {
        "/first": (302, {"Location": "/other"}, {}),
        "/other": _page("a"),
    }
    assert len(_onedrive()) == 1
    assert server.asked == [("/first", "Bearer token"), ("/other", None)]


def test_a_listing_has_a_limit(monkeypatch):
    monkeypatch.setattr("openkb.connectors.backend._MAX_PAGES", 3)
    seen: set[str] = set()
    for token in "abc":
        check_next_page("S3", token, seen)
    with pytest.raises(ProviderError, match="S3 listing failed: it has no end"):
        check_next_page("S3", "d", seen)


def test_s3_and_drive_stop_in_a_circle(monkeypatch):
    from openkb.connectors.s3 import S3Backend

    def pages(**_kwargs):
        while True:
            yield {"IsTruncated": True, "NextContinuationToken": "t"}

    client = SimpleNamespace(get_paginator=lambda _name: SimpleNamespace(paginate=pages))
    binding = S3Binding(name="n", bucket="b", region="r", prefix="")
    with pytest.raises(ProviderError, match="S3 listing failed: it has no end"):
        S3Backend(binding, "k", "s", client=client).list_objects()

    answer = {"files": [], "nextPageToken": "t"}
    files = SimpleNamespace(list=lambda **_: SimpleNamespace(execute=lambda: answer))
    service = SimpleNamespace(files=lambda: files)
    monkeypatch.setattr(
        gdrive, "_load_google", lambda: (lambda **_: None, lambda *_, **__: service, None)
    )
    with pytest.raises(ProviderError, match="Drive listing failed: it has no end"):
        gdrive._GoogleClient("token").list_folder("folder")


def test_sync_waits_as_long_as_the_server_asks(server, monkeypatch):
    waited: list[int] = []

    def sleep(seconds: int) -> None:
        waited.append(seconds)
        server.answers = {"/first": _page("a")}

    monkeypatch.setattr(sync.time, "sleep", sleep)
    server.answers = {"/first": (429, {"Retry-After": "5"}, {})}
    assert sync._retry(_onedrive, sync._Patience()) and waited == [5]

    server.answers = {"/first": (429, {"Retry-After": "3600"}, {})}
    with pytest.raises(TransientError, match="try again in 3600 seconds"):
        sync._retry(_onedrive, sync._Patience())
    server.answers = {"/first": (503, {"Retry-After": "Fri, 31 Dec 2027 23:59:59 GMT"}, {})}
    with pytest.raises(TransientError):
        sync._retry(_onedrive, sync._Patience())
    assert waited == [5]


@pytest.mark.parametrize(
    ("status", "text"),
    [(404, "no such folder or file"), (403, "refused access"), (400, "HTTP 400")],
)
def test_an_error_says_what_to_do(server, status, text):
    server.answers = {"/first": (status, {}, {})}
    with pytest.raises(ProviderError, match=f"OneDrive .*{text}"):
        _onedrive()
    error = Exception()
    error.resp = SimpleNamespace(status=status)  # type: ignore[attr-defined]
    with pytest.raises(ProviderError, match=f"Drive .*{text}"):
        gdrive._translate(error)


def test_too_many_requests_at_google():
    class Answer(dict):
        status = 403

    error = Exception()
    error.resp = Answer({"retry-after": "7"})  # type: ignore[attr-defined]
    error.content = b'{"errors": [{"reason": "userRateLimitExceeded"}]}'  # type: ignore[attr-defined]
    with pytest.raises(TransientError) as caught:
        gdrive._translate(error)
    assert caught.value.wait == 7


class _Bucket:
    def __init__(self, *objects: RemoteObject) -> None:
        self.objects = list(objects)

    def list_objects(self):
        return self.objects

    def download(self, obj, dest):
        dest.write_text(obj.name, encoding="utf-8")


def test_a_long_name_and_a_google_doc(tmp_path):
    kb = make_kb(tmp_path)
    binding = GDriveBinding(name="n", folder_id="folder")
    upsert_binding(kb, binding)
    long = "д" * 130 + ".md"
    names = [long, "д" * 130 + "2.md", "Plan"]
    objects = [
        RemoteObject(f"gdrive://folder/{i}", name, str(i), "1", online_only=name == "Plan")
        for i, name in enumerate(names)
    ]
    seen = []

    def add(path, kb_dir, identity):
        seen.append(path.name)
        return add_document(path, kb_dir, identity)

    report = sync._sync_one(kb, binding, _Bucket(*objects), add, remove_document)

    assert (report.added, report.skipped, report.failed) == (2, 1, 0)
    assert all(name.endswith(".md") and len(name.encode()) <= 200 for name in seen)
    assert len(set(seen)) == 2
    (doc,) = report.not_processed
    assert (doc.name, doc.reason_code) == ("Plan", "online_only")
    assert "only in Google Drive" in doc.message


def test_a_state_file_with_damaged_bytes(tmp_path):
    kb = make_kb(tmp_path)
    state_path(kb).write_bytes(b"\xff\xfe{")
    assert read_state(kb) == {}
    assert sync.binding_views(kb) == []


def test_another_endpoint_with_the_same_bucket(tmp_path):
    kb = make_kb(tmp_path)

    def bind(bucket, endpoint):
        return upsert_binding(
            kb, S3Binding(name="n", bucket=bucket, region="r", prefix="", endpoint_url=endpoint)
        )

    bind("b", "http://127.0.0.1:1")
    assert "replaces those whose object has the same name" in bind("b", "http://127.0.0.1:2")
    assert "remain in the wiki." in bind("other", "http://127.0.0.1:2")


def test_an_old_sign_in_in_the_environment_is_named(tmp_path, monkeypatch):
    kb = make_kb(tmp_path)
    monkeypatch.setenv(ONEDRIVE_REFRESH_TOKEN, "old")

    def refuse(_token):
        raise oauth.AuthRejected("no")

    def never():
        raise AssertionError("a new sign-in would be saved to .env and not used")

    with pytest.raises(ProviderError, match=f"{ONEDRIVE_REFRESH_TOKEN} is no longer valid. Remove"):
        oauth.token_from_sign_in(
            kb,
            token_key=ONEDRIVE_REFRESH_TOKEN,
            refresh=refuse,
            sign_in=never,
            non_interactive=False,
        )


def test_an_old_sign_in_from_the_env_file_opens_the_browser(tmp_path, monkeypatch):
    """The CLI has loaded the file into the environment by then."""
    kb = make_kb(tmp_path)
    (kb / ".env").write_text(f"{ONEDRIVE_REFRESH_TOKEN}=old\n", encoding="utf-8")
    monkeypatch.setenv(ONEDRIVE_REFRESH_TOKEN, "old")

    def refresh(token):
        if token == "old":
            raise oauth.AuthRejected("no")
        return "access", None

    token = oauth.token_from_sign_in(
        kb,
        token_key=ONEDRIVE_REFRESH_TOKEN,
        refresh=refresh,
        sign_in=lambda: "new",
        non_interactive=False,
    )
    assert token == "access"
    assert resolve_connector_credential(kb, ONEDRIVE_REFRESH_TOKEN) == "new"
    assert f"{ONEDRIVE_REFRESH_TOKEN}=new" in (kb / ".env").read_text(encoding="utf-8")


def test_a_wrong_client_secret_does_not_ask_for_a_new_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv(ONEDRIVE_REFRESH_TOKEN, "good")

    def refuse(_token):
        oauth._raise_oauth_error({"error": "invalid_client"}, 401)

    with pytest.raises(ProviderError, match="client secret was refused"):
        oauth.token_from_sign_in(
            make_kb(tmp_path),
            token_key=ONEDRIVE_REFRESH_TOKEN,
            refresh=refuse,
            sign_in=lambda: pytest.fail("the browser cannot help"),
            non_interactive=False,
        )


def test_one_source_waits_five_minutes_at_most(monkeypatch):
    waited: list[int] = []
    monkeypatch.setattr(sync.time, "sleep", waited.append)

    def busy():
        raise TransientError("busy", wait="50")

    patience = sync._Patience()
    for _file in range(100):
        with pytest.raises(TransientError):
            sync._retry(busy, patience)
    assert sum(waited) == sync.MAX_WAIT_PER_SOURCE


@pytest.mark.parametrize(
    ("reason", "text"),
    [("accessNotConfigured", "API is not switched on"), ("dailyLimitExceeded", "is used up")],
)
def test_google_refuses_for_another_reason_than_the_file(reason, text):
    error = Exception()
    error.resp = SimpleNamespace(status=403)  # type: ignore[attr-defined]
    error.content = f'{{"errors": [{{"reason": "{reason}"}}]}}'.encode()  # type: ignore[attr-defined]
    with pytest.raises(ProviderError, match=text):
        gdrive._translate(error)


def test_drive_tries_a_cut_off_answer_again():
    class IncompleteRead(Exception):
        pass

    with pytest.raises(TransientError):
        gdrive._translate(IncompleteRead())
    with pytest.raises(ProviderError):
        onedrive._translate(urllib.error.HTTPError("u", 404, "gone", None, None))
