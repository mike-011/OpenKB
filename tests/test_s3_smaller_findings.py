"""Warnings, limits and error texts of the S3 source (Refs #745, #746, #750)."""

from __future__ import annotations

import importlib.util
import os
import socket
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient
from s3_test_server import S3TestServer, add_document, documents, listing, make_kb, remove_document

from openkb.api import create_app
from openkb.cli import cli
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.s3 import S3Backend
from openkb.connectors.state import read_state
from openkb.connectors.store import config_path, load_bindings, upsert_binding
from openkb.connectors.sync import sync_bindings

pytest.importorskip("boto3")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("AWS_", "OPENKB_S3_")) or name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setattr("boto3.DEFAULT_SESSION", None)


@pytest.fixture
def server():
    made: list[S3TestServer] = []

    def start(objects=None) -> S3TestServer:
        made.append(S3TestServer(objects))
        return made[-1]

    yield start
    for item in made:
        item.close()


def _bind(kb, endpoint, *, bucket="docs"):
    upsert_binding(kb, parse_s3_binding(name="n", region="", bucket=bucket, endpoint_url=endpoint))


def _sync(kb, name=None):
    return sync_bindings(kb, name=name, add=add_document, remove=remove_document).reports


def _cli(kb, *args):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb), "source", *args])


def _cli_add(kb, endpoint):
    return _cli(kb, "add", "s3", "--name", "n", "--bucket", "docs", "--endpoint-url", endpoint)


# --- #745: plain http to a public host ----------------------------------------


@pytest.mark.parametrize(
    ("endpoint", "warned"),
    [
        ("http://s3.noname099.xyz", True),
        ("http://8.8.8.8:9000", True),
        ("https://s3.noname099.xyz", False),
        ("http://127.0.0.1:9000", False),
        ("http://2130706433:9000", False),
        ("http://[::1]:9000", False),
        ("http://192.168.0.17:9000", False),
        ("http://localhost:9000", False),
        ("http://minio:9000", False),
        ("http://nas.local:9000", False),
    ],
)
def test_plain_http_to_a_public_host_is_warned_about(tmp_path, monkeypatch, endpoint, warned):
    kb = make_kb(tmp_path)
    added = _cli_add(kb, endpoint)
    assert added.exit_code == 0, added.output
    assert ("Warning" in added.output and "not encrypted" in added.output) is warned
    assert len(load_bindings(kb)) == 1

    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda _: kb)
    answer = TestClient(create_app(), base_url="http://localhost").post(
        "/api/v1/connectors",
        headers={"Authorization": "Bearer secret"},
        json={"kb": "test-kb", "name": "n", "bucket": "docs", "endpoint_url": endpoint},
    )
    assert answer.status_code == 200
    assert ("not encrypted" in answer.json()["message"]) is warned


# --- #746: smaller findings of the first review --------------------------------


@pytest.mark.parametrize(
    "host",
    ["min_io", "h..xyz", "<ACCOUNT_ID>.r2.cloudflarestorage.com", "-a.xyz", "приклад.укр"],
)
def test_a_host_that_s3_clients_refuse_is_not_saved(tmp_path, host):
    kb = make_kb(tmp_path)
    added = _cli_add(kb, f"https://{host}")
    assert added.exit_code == 1
    assert "S3 endpoint host is not valid" in added.output
    assert load_bindings(kb) == []


def test_a_long_cyrillic_file_name_is_downloaded(tmp_path, server):
    name = "ї" * 126 + ".md"  # 255 bytes, the longest name a file system takes
    one = server({name: b"text"})
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    (report,) = _sync(kb)
    assert (report.ok, report.added, report.error) == (True, 1, None)


def test_a_dead_endpoint_does_not_block_for_long():
    for endpoint in ("", "http://127.0.0.1:9000"):
        binding = parse_s3_binding(
            name="n", region="us-east-1", bucket="docs", endpoint_url=endpoint
        )
        config = S3Backend(binding, "AKIA_TEST", "secret-test")._s3().meta.config
        assert (config.connect_timeout, config.read_timeout) == (10, 30)
        assert config.retries["total_max_attempts"] == 3


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_named_and_not_followed(tmp_path, server, status):
    one = server()
    one.answer = lambda *_: (status, b"", {"Location": "http://192.168.0.17/hidden"})
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    (report,) = _sync(kb)
    assert "redirect" in (report.error or "")
    assert "hidden" not in (report.error or "")
    assert len(one.requests) == 1


@pytest.mark.parametrize("declared", [True, False])
def test_a_file_over_the_download_cap_is_refused(tmp_path, server, monkeypatch, declared):
    monkeypatch.setattr("openkb.connectors.s3.MAX_DOWNLOAD_BYTES", 1024, raising=False)
    one = server({"big.md": b"x" * 2048, "small.md": b"x" * 1024})
    if not declared:

        def chunked(srv, parts, query):
            if not parts.path.endswith("big.md"):
                return None
            body = b"800\r\n" + b"x" * 2048 + b"\r\n0\r\n\r\n"
            return 200, body, {"Transfer-Encoding": "chunked", "Content-Length": ""}

        one.answer = chunked
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    (report,) = _sync(kb)
    assert (report.added, report.failed) == (1, 1)
    assert "1024-byte download cap" in (report.error or "")
    assert list(documents(kb)) == ["s3://docs/small.md"]


def test_a_cut_off_download_is_tried_again(tmp_path, server):
    one = server({"a.md": b"complete text"})
    cut: list[int] = []

    def answer(srv, parts, query):
        if parts.path.endswith("a.md") and not cut:
            cut.append(1)
            return 200, b"complete", {"Content-Length": "13", "Connection": "close"}
        return None

    one.answer = answer
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    (report,) = _sync(kb)
    assert (report.ok, report.added) == (True, 1)
    assert cut and documents(kb) == {"s3://docs/a.md": "complete text"}


def test_a_saved_binding_that_cannot_be_used_is_reported(tmp_path, server, monkeypatch):
    kb = make_kb(tmp_path)
    _bind(kb, server({"a.md": b"text"}).url)
    raw = yaml.safe_load(config_path(kb).read_text(encoding="utf-8"))
    bad = {
        "name": "bad",
        "provider": "s3",
        "bucket": "docs",
        "endpoint_url": "ftp://denegv2030.net",
    }
    raw["connectors"] += [bad, {"name": "odd", "provider": "dropbox"}]
    config_path(kb).write_text(yaml.safe_dump(raw), encoding="utf-8")
    good, first, second = _sync(kb)
    assert good.ok and good.added == 1
    assert (first.name, first.ok, second.name, second.ok) == ("bad", False, "odd", False)
    assert "http:// or https://" in (first.error or "")
    assert "dropbox" in (second.error or "")
    # Asked for by name: the reason, not "No binding named".
    result = _cli(kb, "sync", "bad")
    assert result.exit_code == 1
    assert "http:// or https://" in result.output
    assert "http:// or https://" in _cli(kb, "list").output
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda _: kb)
    listed = TestClient(create_app(), base_url="http://localhost").get(
        "/api/v1/connectors", headers={"Authorization": "Bearer secret"}, params={"kb": "k"}
    )
    assert listed.status_code == 200
    assert [row["name"] for row in listed.json()["connectors"]] == ["n", "bad", "odd"]
    assert _cli(kb, "remove", "bad").exit_code == 0


# --- #750: smaller findings of the second review ------------------------------

_KEY = "<Contents><Key>a.md</Key><ETag>e</ETag></Contents>"
_TOKEN = "<NextContinuationToken>z</NextContinuationToken>"


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(f"<IsTruncated>false</IsTruncated>{_TOKEN}{_KEY}", id="false-and-token"),
        pytest.param(f"<IsTruncated>True</IsTruncated>{_TOKEN}{_KEY}", id="capital-True"),
        pytest.param(f"<IsTruncated>1</IsTruncated>{_TOKEN}{_KEY}", id="number-1"),
        pytest.param(f"<IsTruncated/>{_TOKEN}{_KEY}", id="empty-tag"),
        pytest.param("<IsTruncated>false</IsTruncated><KeyCount>2</KeyCount>", id="no-keys"),
        pytest.param(
            f"<IsTruncated>false</IsTruncated><KeyCount>2</KeyCount>{_KEY}", id="key-missing"
        ),
    ],
)
def test_a_listing_that_contradicts_itself_removes_nothing(tmp_path, server, fields):
    one = server({"a.md": b"a", "b.md": b"b"})
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    assert _sync(kb)[0].added == 2
    one.answer = lambda *_: listing(fields)
    (report,) = _sync(kb)
    assert (report.ok, report.removed) == (False, 0)
    assert "Nothing was removed" in (report.error or "")
    assert len(documents(kb)) == 2


def test_a_listing_with_a_right_key_count_is_accepted(tmp_path, server):
    one = server({"a.md": b"a"})
    folder = "<Contents><Key>sub/</Key><ETag>e</ETag></Contents>"
    one.answer = lambda srv, parts, query: (
        listing(f"<IsTruncated>false</IsTruncated><KeyCount>2</KeyCount>{_KEY}{folder}")
        if "list-type" in query
        else None
    )
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    (report,) = _sync(kb)
    assert (report.ok, report.added) == (True, 1)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("AccessDenied", "S3 error (AccessDenied)"),
        ("/srv/secret path and AKIATEST", "S3 error (403)"),
        ("a" * 65, "S3 error (403)"),
    ],
)
def test_only_an_error_code_is_taken_from_the_remote_answer(tmp_path, server, code, expected):
    one = server()
    one.answer = lambda *_: (403, f"<Error><Code>{code}</Code></Error>".encode(), {})
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    assert _sync(kb)[0].error == expected


def test_an_unexpected_error_is_saved(tmp_path, server, monkeypatch):
    one = server({"a.md": b"a"})
    kb = make_kb(tmp_path)
    _bind(kb, one.url)
    _sync(kb)
    versions = read_state(kb)["n"]["versions"]

    def broken(*_):
        raise RuntimeError("/srv/secret path")

    (report,) = sync_bindings(kb, backend_for=broken, bundle=None).reports
    assert report.ok is False and report.error
    saved = read_state(kb)["n"]
    assert saved["error"] == report.error
    assert "secret" not in saved["error"]

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("openkb.connectors.sync.update_state", full_disk)
    assert sync_bindings(kb, backend_for=broken, bundle=None).reports[0].error == report.error
    assert saved["versions"] == versions


def test_a_client_that_cannot_be_built_is_a_short_error(tmp_path, caplog):
    kb = make_kb(tmp_path)
    upsert_binding(kb, parse_s3_binding(name="n", region="us east", bucket="docs"))
    result = _cli(kb, "sync")
    assert result.exit_code == 1
    assert "check the endpoint host and the region" in result.output
    assert "Traceback" not in result.output + caplog.text
    assert read_state(kb)["n"]["error"]


def test_a_dead_port_and_an_unknown_name_have_different_errors(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        dead = probe.getsockname()[1]
    kb = make_kb(tmp_path)
    _bind(kb, f"http://127.0.0.1:{dead}")
    assert "refused or cannot be reached" in (_sync(kb)[0].error or "")

    def unknown(*args, **kwargs):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    _bind(kb, "https://s3.noname099.xyz")
    assert "name could not be resolved" in (_sync(kb)[0].error or "")


def test_the_live_run_masks_the_normalized_endpoint(monkeypatch, capsys):
    path = Path(__file__).parent / "live" / "conftest.py"
    spec = importlib.util.spec_from_file_location("live_conftest", path)
    assert spec is not None and spec.loader is not None
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)
    monkeypatch.setenv("OPENKB_S3_ENDPOINT_URL", "https://s3.noname099.xyz/")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    live.pytest_configure()
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    live.pytest_configure()
    assert capsys.readouterr().out == "::add-mask::https://s3.noname099.xyz\n"
