"""What `openkb add` does for a folder (#1045) holds for all work with many documents.

A recompile and a source sync (#1091) and an upload (#1083) stop at the first refused
connection too, and a proxy that refuses is named as a proxy.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.add_failure import note_failure, refused_server
from openkb.api import create_app
from openkb.cli import cli
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.state import read_state
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import sync_bindings
from openkb.state import HashRegistry
from tests.test_add_stops_at_refused_server import _add, _use, dead_port, kb, papers

__all__ = ["dead_port", "kb", "papers"]  # the fixtures

HEADERS = {"Authorization": "Bearer secret"}


@pytest.fixture
def client(kb, monkeypatch, dead_port):
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setenv("OPENKB_KB_ROOT", str(kb.parent))
    _use(kb, monkeypatch, f"http://127.0.0.1:{dead_port}/v1")
    return TestClient(create_app(), base_url="http://localhost")


def _indexed(kb: Path, *names: str) -> None:
    registry = HashRegistry(kb / ".openkb" / "hashes.json")
    for name in names:
        registry.add(f"h_{name}", {"name": f"{name}.md", "doc_name": name, "type": "md"})
        (kb / "wiki" / "sources" / f"{name}.md").write_text(f"# {name}\n\nMinutes.\n")


def test_a_recompile_of_all_stops(kb, monkeypatch, dead_port):
    _indexed(kb, "a", "b", "c")
    _use(kb, monkeypatch, f"http://127.0.0.1:{dead_port}/v1")
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "recompile", "--all", "--yes"])
    assert result.exit_code == 1
    assert re.findall(r"Recompiling short doc (\w)", result.output) == ["a"], result.output
    assert f"the model server at http://127.0.0.1:{dead_port} refuses" in result.output
    assert "2 more document(s) were not tried" in result.output


@pytest.mark.parametrize("stream", [False, True])
def test_a_recompile_over_rest_stops(client, kb, stream):
    _indexed(kb, "a", "b", "c")
    response = client.post(
        "/api/v1/recompile",
        headers=HEADERS,
        json={"kb": kb.name, "all_docs": True, "stream": stream},
    )
    assert response.status_code == 200, response.text
    final = _frames(response.text, "final")[0] if stream else response.json()
    assert [doc["name"] for doc in final["docs"]] == ["a"]
    assert (final["total"], final["skipped"], final["not_tried"]) == (3, 1, 2)
    assert "refuses connections; start it or correct its address" in final["docs"][0]["message"]


def _frames(text: str, event: str) -> list[dict]:
    frames = [frame for frame in text.split("\n\n") if frame.startswith(f"event: {event}\n")]
    return [json.loads(frame.split("data: ", 1)[1]) for frame in frames]


@pytest.mark.parametrize("stream", ["false", "true"])
def test_an_upload_of_many_files_stops(client, kb, stream):
    names = ["a.md", "b.md", "photo.zip", "c.md"]
    response = client.post(
        "/api/v1/add",
        headers=HEADERS,
        data={"kb": kb.name, "stream": stream},
        files=[("files", (name, f"# {name}\n\nMinutes.\n".encode())) for name in names],
    )
    assert response.status_code == 200, response.text
    files = _frames(response.text, "file_done") if stream == "true" else response.json()["files"]
    assert [(item["original_name"], item["status"], item["reason_code"]) for item in files] == [
        ("a.md", "failed", "model_refused"),
        ("b.md", "failed", "not_tried"),
        ("photo.zip", "skipped", "unsupported"),
        ("c.md", "failed", "not_tried"),
    ]
    assert "127.0.0.1" not in response.text
    kept = {path.name for path in (kb / "raw").iterdir()}
    assert not kept & {"b.md", "c.md"}


class _Bucket:
    def __init__(self, **objects: str) -> None:
        self.objects, self.fetched = objects, []

    def list_objects(self) -> list[RemoteObject]:
        return [
            RemoteObject(identity=f"s3://acme/{name}.md", name=f"{name}.md", version=text)
            for name, text in self.objects.items()
        ]

    def download(self, obj: RemoteObject, dest: Path) -> None:
        self.fetched.append(obj.name)
        dest.write_text(f"# Minutes\n\n{obj.version}\n")


def _sync(kb: Path, bucket: _Bucket, **options):
    options.setdefault("bundle", None)
    return sync_bindings(kb, backend_for=lambda *_: bucket, **options).reports[0]


@pytest.fixture
def source(kb, monkeypatch, dead_port):
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "test-id")
    monkeypatch.setenv("OPENKB_S3_SECRET_ACCESS_KEY", "test-secret-0000")
    upsert_binding(
        kb, parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="")
    )
    _use(kb, monkeypatch, f"http://127.0.0.1:{dead_port}/v1")
    return kb


def test_a_source_sync_stops_and_the_next_one_fetches_the_rest(source, dead_port):
    bucket = _Bucket(a="one", b="two", c="three")
    report = _sync(source, bucket)
    assert bucket.fetched == ["a.md"]
    assert (report.ok, report.failed) == (False, 1)
    assert f"the model server at http://127.0.0.1:{dead_port} refuses" in report.error
    assert "2 more file(s) were not tried" in report.error
    assert "not tried" in read_state(source)["papers"]["error"]
    bucket.fetched.clear()
    _sync(source, bucket, add=lambda *_args, **_kwargs: "added")
    assert bucket.fetched == ["a.md", "b.md", "c.md"]


def test_a_renamed_object_keeps_its_document_when_the_sync_stops(source):
    """The new name was not tried, so the old one must not count as deleted yet."""
    removed: list[str] = []

    def add(_path, kb_dir, identity):
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        registry.add("h_old", {"name": "old.md", "doc_name": "old", "path": identity})
        return "added"

    def remove(_kb, identity):
        removed.append(identity)
        return "removed"

    _sync(source, _Bucket(old="same"), add=add)
    renamed = _Bucket(a="one", renamed="same")
    _sync(source, renamed, remove=remove)
    assert renamed.fetched == ["a.md"]
    assert removed == []
    assert "s3://acme/old.md" in read_state(source)["papers"]["versions"]
    _sync(source, _Bucket(a="one"), add=lambda *_args, **_kwargs: "skipped", remove=remove)
    assert removed == ["s3://acme/old.md"]


@pytest.mark.parametrize("proxy", ["http://me:secret@127.0.0.1:{port}", "127.0.0.1:{port}"])
def test_a_proxy_that_refuses_is_named(kb, papers, monkeypatch, dead_port, proxy):
    _use(kb, monkeypatch, "http://192.168.0.7:9/v1")
    monkeypatch.setenv("HTTP_PROXY", proxy.format(port=dead_port))
    monkeypatch.setenv("NO_PROXY", "")
    _, output = _add(kb, papers)
    assert f"Stopped: the proxy at http://127.0.0.1:{dead_port} refuses connections" in output
    assert "192.168.0.7" not in output.split("Stopped:")[1]
    assert "secret" not in output


def test_a_server_that_is_reached_without_the_proxy_is_named(kb, papers, monkeypatch, dead_port):
    _use(kb, monkeypatch, f"http://127.0.0.1:{dead_port}/v1")
    monkeypatch.setenv("HTTP_PROXY", "http://192.168.0.7:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    _, output = _add(kb, papers)
    assert f"Stopped: the model server at http://127.0.0.1:{dead_port} refuses" in output


@pytest.mark.parametrize("no_proxy", ["::1", "[::1]:9"])
def test_an_ipv6_server_outside_of_the_proxy_is_named(monkeypatch, no_proxy):
    monkeypatch.setenv("HTTP_PROXY", "http://192.168.0.7:9")
    monkeypatch.setenv("NO_PROXY", no_proxy)
    error = httpx.ConnectError("no", request=httpx.Request("POST", "http://[::1]:9/v1"))
    error.__cause__ = ConnectionRefusedError()
    note_failure(error)
    assert refused_server() == "the model server at http://[::1]:9"
