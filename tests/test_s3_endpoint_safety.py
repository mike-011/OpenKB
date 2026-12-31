"""An S3 sync never mixes or deletes documents of another place (Refs #742, #743, #749)."""

from __future__ import annotations

import os
import socket
from urllib.parse import urlsplit

import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient
from s3_test_server import S3TestServer, add_document, documents, make_kb, remove_document

from openkb.api import create_app
from openkb.cli import cli
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.s3 import S3Backend
from openkb.connectors.state import read_state
from openkb.connectors.store import config_path, load_bindings, remove_binding, upsert_binding
from openkb.connectors.sync import sync_bindings

pytest.importorskip("boto3")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("AWS_", "OPENKB_S3_")) or name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    # boto3 keeps one session, and with it the config file it read first.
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


def _binding(name, endpoint="", *, bucket="docs", prefix="", region="us-east-1"):
    return parse_s3_binding(
        name=name, region=region, bucket=bucket, prefix=prefix, endpoint_url=endpoint
    )


def _sync(kb, name=None):
    return sync_bindings(kb, name=name, add=add_document, remove=remove_document).reports


def _cli_add(kb, *args):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb), "source", "add", "s3", *args])


def _rest(monkeypatch, kb, path, **body):
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda _: kb)
    client = TestClient(create_app(), base_url="http://localhost")
    headers = {"Authorization": "Bearer secret"}
    return client.post(path, headers=headers, json={"kb": "test-kb", **body})


# --- #742: the same bucket name at two endpoints ----------------------------

R2 = "https://s3.noname099.xyz"
MINIO = "http://127.0.0.1:9000"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param((R2, ""), (MINIO, ""), id="two-endpoints"),
        pytest.param(("", ""), (MINIO, ""), id="amazon-and-an-endpoint"),
        pytest.param((R2, "a/"), (MINIO, "a/b/"), id="nested-prefix"),
        pytest.param((R2, "a/b/"), (MINIO, "a/"), id="nested-prefix-other-way"),
        pytest.param((R2, "a"), (MINIO, "a/b"), id="prefix-is-text-not-a-folder"),
    ],
)
def test_a_second_place_with_the_same_page_names_is_refused(tmp_path, first, second):
    kb = make_kb(tmp_path)
    upsert_binding(kb, _binding("one", first[0], prefix=first[1]))
    before = config_path(kb).read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="`one`"):
        upsert_binding(kb, _binding("two", second[0], prefix=second[1]))
    assert config_path(kb).read_text(encoding="utf-8") == before


def test_bindings_that_cannot_collide_are_saved(tmp_path):
    kb = make_kb(tmp_path)
    for item in (
        _binding("one", R2, prefix="a/"),
        _binding("same-endpoint", R2, prefix="b/"),
        _binding("same-endpoint-inside", R2, prefix="a/x/"),
        _binding("other-prefix", MINIO, prefix="c/"),
        _binding("other-bucket", MINIO, bucket="docs2", prefix="a/"),
    ):
        upsert_binding(kb, item)
    # The same name is a replacement, not a second binding.
    upsert_binding(kb, _binding("one", MINIO, prefix="c/d/"))
    assert len(load_bindings(kb)) == 5


def test_the_refusal_on_the_command_line_and_over_rest(tmp_path, monkeypatch):
    kb = make_kb(tmp_path)
    assert _cli_add(kb, "--name", "a", "--endpoint-url", R2, "--bucket", "docs").exit_code == 0
    refused = _cli_add(kb, "--name", "b", "--endpoint-url", MINIO, "--bucket", "docs")
    assert refused.exit_code == 1
    assert "`a`" in refused.output and "Traceback" not in refused.output
    answer = _rest(
        monkeypatch, kb, "/api/v1/connectors", name="b", bucket="docs", endpoint_url=MINIO
    )
    assert answer.status_code == 400
    assert "`a`" in answer.json()["detail"]
    assert [item.name for item in load_bindings(kb)] == ["a"]


def _two_places(tmp_path, server):
    """A knowledge base that an older version filled from both places."""
    kb = make_kb(tmp_path)
    one = server({"same.md": b"of one", "one.md": b"1"})
    two = server({"same.md": b"of two", "two.md": b"2"})
    upsert_binding(kb, _binding("one", one.url))
    assert _sync(kb)[0].added == 2
    raw = yaml.safe_load(config_path(kb).read_text(encoding="utf-8"))
    raw["connectors"].append({"name": "two", "provider": "s3", **_binding("x", two.url).location()})
    config_path(kb).write_text(yaml.safe_dump(raw), encoding="utf-8")
    return kb, one, two


@pytest.mark.parametrize("name", [None, "two"])
def test_saved_bindings_that_collide_are_not_synced(tmp_path, server, name):
    kb, one, two = _two_places(tmp_path, server)
    kept, versions = documents(kb), read_state(kb)["one"]["versions"]
    one.objects, one.requests, two.requests = {}, [], []
    reports = _sync(kb, name)
    assert [item.ok for item in reports] == [False] * len(reports)
    assert "`one`" in (reports[-1].error or "")
    assert "Nothing was removed" in (reports[-1].error or "")
    assert one.requests == two.requests == []
    assert documents(kb) == kept
    state = read_state(kb)
    assert state["one"]["versions"] == versions
    assert state["two"]["error"] == reports[-1].error


def test_removing_one_of_the_two_lets_the_other_sync_again(tmp_path, server):
    kb, one, _two = _two_places(tmp_path, server)
    _sync(kb)
    remove_binding(kb, "two")
    one.requests = []
    (report,) = _sync(kb)
    assert (report.ok, report.skipped, report.removed) == (True, 2, 0)
    # No second download of what is already there.
    assert len(one.requests) == 1


def test_adding_a_binding_again_compiles_its_own_version_of_every_document(tmp_path, server):
    """The documented way back when both places had written the same page."""
    kb, one, _two = _two_places(tmp_path, server)
    remove_binding(kb, "two")
    path = tmp_path / "same.md"
    path.write_bytes(b"of two")
    add_document(path, kb, "s3://docs/same.md")
    upsert_binding(kb, _binding("one", one.url))
    (report,) = _sync(kb)
    assert (report.ok, report.removed) == (True, 0)
    assert documents(kb)["s3://docs/same.md"] == "of one"


# --- #743: AWS settings outside the binding ----------------------------------


@pytest.fixture(params=["AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3", "config-file", "services"])
def redirect_amazon(request, tmp_path, monkeypatch):
    """Point botocore's own settings at another server."""

    def apply(url: str) -> None:
        if request.param.startswith("AWS_"):
            monkeypatch.setenv(request.param, url)
            return
        text = f"[default]\nendpoint_url = {url}\n"
        if request.param == "services":
            text = f"[default]\nservices = mine\n[services mine]\ns3 =\n  endpoint_url = {url}\n"
        path = tmp_path / "aws-config"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setenv("AWS_CONFIG_FILE", str(path))

    return apply


def test_aws_settings_do_not_move_a_binding(redirect_amazon):
    redirect_amazon("http://127.0.0.1:9")
    amazon = S3Backend(_binding("a", region="eu-central-1"), "AKIA_TEST", "secret-test")._s3()
    assert amazon.meta.endpoint_url == "https://s3.eu-central-1.amazonaws.com"
    minio = S3Backend(_binding("m", MINIO), "AKIA_TEST", "secret-test")._s3()
    assert minio.meta.endpoint_url == MINIO


def test_a_server_in_the_aws_settings_cannot_empty_an_amazon_binding(
    tmp_path, server, redirect_amazon, monkeypatch
):
    from botocore.httpsession import URLLib3Session

    kb = make_kb(tmp_path)
    upsert_binding(kb, _binding("papers"))

    class _Amazon:
        def list_objects(self):
            return [RemoteObject(f"s3://docs/{n}.md", f"{n}.md", version="1") for n in "ab"]

        def download(self, obj, dest):
            dest.write_text(obj.name, encoding="utf-8")

    sync_bindings(kb, add=add_document, backend_for=lambda *_: _Amazon())
    assert len(documents(kb)) == 2

    empty = server()
    redirect_amazon(empty.url)
    hosts: list[str | None] = []
    send = URLLib3Session.send

    def only_loopback(self, request):
        hosts.append(urlsplit(request.url).hostname)
        if request.url.startswith(empty.url):
            return send(self, request)
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(URLLib3Session, "send", only_loopback)
    (report,) = _sync(kb)
    assert (report.ok, report.removed) == (False, 0)
    assert len(documents(kb)) == 2
    assert empty.requests == []
    assert set(hosts) == {"docs.s3.amazonaws.com"}


# --- #749: link-local addresses in every spelling ----------------------------

LINK_LOCAL = [
    "http://2852039166",
    "http://0xa9fea9fe",
    "http://0xA9.0xFE.0xA9.0xFE",
    "http://0251.0376.0251.0376",
    "http://169.254.43518",
    "http://169.254.169.254.:80",  # lan-pool-exempt: cloud metadata address, refused on purpose
    "http://\uff11\uff16\uff19.254.169.254",
    "http://[::ffff:169.254.169.254]",  # lan-pool-exempt: the same address, refused on purpose
    "http://[fe80::1%25eth0]:9000",
    # Metadata services outside the link-local ranges (#1052).
    "http://[fd00:ec2::254]",
    "http://[FD00:0EC2:0:0::0254%25eth0]:80",
    "http://[fd20:ce::254]",
    "http://100.100.100.200",
    "http://[fd00:c1::a9fe:a9fe]",  # Oracle Cloud metadata (#1082)
    "http://[fd00:42::42]",  # Scaleway metadata (#1082)
    "http://1684301000.",
    "http://[::ffff:100.100.100.200]",  # Alibaba Cloud via IPv4-mapped IPv6
]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://100.100.100.201:9000",
        "http://[fd00:ec2::253]:9000",
        "http://[fd20:ce::255]:9000",
        "http://[fd00:c1::a9fe:a9ff]:9000",  # neighbour of Oracle Cloud metadata (#1082)
        "http://[fd00:42::43]:9000",  # neighbour of Scaleway metadata (#1082)
    ],
)
def test_a_neighbour_of_a_metadata_address_is_accepted(tmp_path, endpoint):
    kb = make_kb(tmp_path)
    added = _cli_add(kb, "--name", "n", "--bucket", "docs", "--endpoint-url", endpoint)
    assert added.exit_code == 0, added.output


@pytest.mark.parametrize("endpoint", LINK_LOCAL)
def test_every_spelling_of_a_link_local_address_is_refused(tmp_path, monkeypatch, endpoint):
    kb = make_kb(tmp_path)
    added = _cli_add(kb, "--name", "n", "--bucket", "docs", "--endpoint-url", endpoint)
    assert added.exit_code == 1
    assert "link-local" in added.output
    answer = _rest(
        monkeypatch, kb, "/api/v1/connectors", name="n", bucket="docs", endpoint_url=endpoint
    )
    assert answer.status_code == 400
    assert "link-local" in answer.json()["detail"]
    assert load_bindings(kb) == []


@pytest.fixture
def names(monkeypatch):
    """A resolver for tests: name -> one answer per lookup, the last one repeats."""
    table: dict[str, list[list[str]]] = {}
    lookups: list[str] = []
    real = socket.getaddrinfo

    def fake(host, port, *args, **kwargs):
        answers = table.get(host)
        if answers is None:
            return real(host, port, *args, **kwargs)
        lookups.append(host)
        found = answers.pop(0) if len(answers) > 1 else answers[0]
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port, 0, 0) if ":" in address else (address, port),
            )
            for address in found
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return table, lookups


METADATA = "169.254.169.254"  # lan-pool-exempt: cloud metadata address, refused on purpose


@pytest.mark.parametrize(
    "addresses",
    [
        [METADATA, "fe80::1"],
        ["fd00:ec2::254", "fd20:ce::254"],
        ["100.100.100.200"],
        ["fd00:c1::a9fe:a9fe"],  # Oracle Cloud metadata (#1082)
        ["fd00:42::42"],  # Scaleway metadata (#1082)
    ],
)
def test_a_name_that_resolves_to_a_metadata_address_is_never_connected(
    tmp_path, names, monkeypatch, addresses
):
    table, _ = names
    table["metadata.noname099.xyz"] = [addresses]
    kb = make_kb(tmp_path)
    upsert_binding(kb, _binding("n", "http://metadata.noname099.xyz"))
    connected: list[object] = []
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: connected.append(address))
    (report,) = _sync(kb)
    assert report.ok is False
    assert "link-local" in (report.error or "")
    assert connected == []


def test_the_connection_goes_to_the_address_that_was_checked(tmp_path, names, server):
    """A second answer of the name server cannot move the connection."""
    table, lookups = names
    table["s3.noname099.xyz"] = [["fe80::1", "127.0.0.1"], [METADATA]]
    one = server({"a.md": b"text"})
    backend = S3Backend(
        _binding("n", f"http://s3.noname099.xyz:{one.port}"), "AKIA_TEST", "secret-test"
    )
    assert [item.name for item in backend.list_objects()] == ["a.md"]
    assert lookups == ["s3.noname099.xyz"]


def test_the_next_address_is_tried_when_one_is_dead(names, server):
    table, _ = names
    one = server({"a.md": b"text"})
    table["s3.noname099.xyz"] = [["::1", "127.0.0.1"]]  # the server listens on IPv4 only
    backend = S3Backend(
        _binding("n", f"http://s3.noname099.xyz:{one.port}"), "AKIA_TEST", "secret-test"
    )
    assert len(backend.list_objects()) == 1


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "127.1", "2130706433"])
def test_a_local_server_still_syncs(tmp_path, server, host):
    one = server({"a.md": b"text"})
    kb = make_kb(tmp_path)
    upsert_binding(kb, _binding("n", f"http://{host}:{one.port}"))
    (report,) = _sync(kb)
    assert (report.ok, report.added) == (True, 1)


def test_an_unknown_name_is_a_connection_error(monkeypatch):
    from botocore.exceptions import EndpointConnectionError

    def unknown(*args, **kwargs):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    client = S3Backend(_binding("n", R2), "AKIA_TEST", "secret-test")._s3()
    monkeypatch.setattr("time.sleep", lambda _: None)
    with pytest.raises(EndpointConnectionError):
        client.list_objects_v2(Bucket="docs")
