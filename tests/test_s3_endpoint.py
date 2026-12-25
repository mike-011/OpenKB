"""S3-compatible endpoints: Cloudflare R2, MinIO, Hetzner and others (Refs #526)."""

from __future__ import annotations

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import cli
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import S3Binding, parse_s3_binding, parse_s3_endpoint
from openkb.connectors.s3 import S3Backend, client_kwargs
from openkb.connectors.state import fresh_entry, is_stale
from openkb.connectors.store import config_path, load_bindings, upsert_binding
from openkb.connectors.sync import binding_views, sync_bindings

# A fictional R2 account id (32 zeros): the shape of a real endpoint, no real account.
R2_ENDPOINT = "https://" + "0" * 32 + ".r2.cloudflarestorage.com"
LOCAL_ENDPOINT = "http://127.0.0.1:9000"


def _kb(tmp_path):
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    (kb / ".env").write_text(
        "OPENKB_S3_ACCESS_KEY_ID=AKIA_TEST\nOPENKB_S3_SECRET_ACCESS_KEY=secret-test\n",
        encoding="utf-8",
    )
    return kb


@pytest.fixture(autouse=True)
def _no_process_keys(monkeypatch):
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)


# --- endpoint validation ----------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        ("   ", ""),
        (R2_ENDPOINT, R2_ENDPOINT),
        (R2_ENDPOINT + "/", R2_ENDPOINT),
        ("  " + R2_ENDPOINT + "  ", R2_ENDPOINT),
        ("HTTPS://S3.Noname099.xyz", "https://s3.noname099.xyz"),
        (LOCAL_ENDPOINT, LOCAL_ENDPOINT),
        ("http://localhost:9000/", "http://localhost:9000"),
        ("http://[::1]:9000", "http://[::1]:9000"),
    ],
)
def test_endpoint_is_normalized(raw, expected):
    assert parse_s3_endpoint(raw) == expected


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("ftp://s3.noname099.xyz", "http:// or https://"),
        ("s3.noname099.xyz", "http:// or https://"),
        ("https://", "no host"),
        ("https://:9000", "no host"),
        (R2_ENDPOINT + "/my-bucket", "must not contain a path"),
        ("https://key:secret@s3.noname099.xyz", "must not contain credentials"),
        ("https://s3.noname099.xyz?x=1", "query or a fragment"),
        ("https://s3.noname099.xyz#top", "query or a fragment"),
        ("https://s3.noname099.xyz:99999", "malformed"),
        ("https://s3 noname099.xyz", "spaces"),
    ],
)
def test_malformed_endpoint_is_a_value_error(raw, message):
    with pytest.raises(ValueError, match=message):
        parse_s3_endpoint(raw)


def test_credentials_never_echo_in_the_endpoint_error():
    with pytest.raises(ValueError) as caught:
        parse_s3_endpoint("https://AKIA_TEST:secret-test@s3.noname099.xyz")
    assert "secret-test" not in str(caught.value)
    assert "AKIA_TEST" not in str(caught.value)


# --- binding ----------------------------------------------------------------


def test_endpoint_without_region_defaults_to_auto():
    binding = parse_s3_binding(name="r2docs", region="", bucket="acme", endpoint_url=R2_ENDPOINT)
    assert binding.region == "auto"
    assert binding.endpoint_url == R2_ENDPOINT


def test_explicit_region_wins_over_the_endpoint_default():
    binding = parse_s3_binding(
        name="hz", region="fsn1", bucket="acme", endpoint_url="https://s3.noname099.xyz"
    )
    assert binding.region == "fsn1"


def test_region_auto_is_accepted_explicitly():
    binding = parse_s3_binding(name="r2", region="auto", bucket="acme", endpoint_url=R2_ENDPOINT)
    assert binding.region == "auto"


def test_aws_binding_still_requires_a_region():
    with pytest.raises(ValueError, match="region is required"):
        parse_s3_binding(name="papers", region="", bucket="acme")


def test_location_and_description_carry_the_endpoint_only_when_set():
    aws = parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="docs/")
    assert aws.location() == {"region": "us-east-1", "bucket": "acme", "prefix": "docs/"}
    assert aws.describe() == "s3://acme/docs/"
    r2 = parse_s3_binding(
        name="r2", region="", bucket="acme", prefix="docs/", endpoint_url=R2_ENDPOINT
    )
    assert r2.location() == {
        "region": "auto",
        "bucket": "acme",
        "prefix": "docs/",
        "endpoint_url": R2_ENDPOINT,
    }
    assert r2.describe() == f"s3://acme/docs/ at {R2_ENDPOINT}"
    # identities and the page prefix do not change: existing pages keep matching
    assert r2.page_prefix() == aws.page_prefix() == "s3://acme/docs/"


def test_binding_saved_before_endpoints_loads_unchanged_and_stays_fresh(tmp_path):
    """A config.yaml and a sync status written by the previous release."""
    kb = _kb(tmp_path)
    config_path(kb).write_text(
        "connectors:\n"
        "- name: papers\n"
        "  provider: s3\n"
        "  region: us-east-1\n"
        "  bucket: acme\n"
        "  prefix: docs/\n",
        encoding="utf-8",
    )
    (bound,) = load_bindings(kb)
    assert bound == S3Binding(name="papers", region="us-east-1", bucket="acme", prefix="docs/")
    assert bound.endpoint_url == ""
    old_entry = fresh_entry("s3", {"region": "us-east-1", "bucket": "acme", "prefix": "docs/"})
    old_entry["last_sync_at"] = "2026-12-01T00:00:00+00:00"
    assert is_stale(bound.provider, bound.location(), old_entry) is False
    assert client_kwargs(bound) == {"region_name": "us-east-1"}


def test_endpoint_round_trips_through_config_and_a_change_marks_it_stale(tmp_path):
    kb = _kb(tmp_path)
    upsert_binding(
        kb, parse_s3_binding(name="r2", region="", bucket="acme", endpoint_url=R2_ENDPOINT)
    )
    assert f"endpoint_url: {R2_ENDPOINT}" in config_path(kb).read_text(encoding="utf-8")
    (bound,) = load_bindings(kb)
    assert bound.endpoint_url == R2_ENDPOINT
    assert bound.region == "auto"
    entry = fresh_entry("s3", bound.location())
    entry["last_sync_at"] = "2026-12-01T00:00:00+00:00"
    assert is_stale(bound.provider, bound.location(), entry) is False
    moved = parse_s3_binding(name="r2", region="", bucket="acme", endpoint_url=LOCAL_ENDPOINT)
    assert is_stale(moved.provider, moved.location(), entry) is True


def test_a_malformed_endpoint_in_config_is_skipped_not_raised(tmp_path):
    kb = _kb(tmp_path)
    config_path(kb).write_text(
        "connectors:\n- name: bad\n  provider: s3\n  region: auto\n  bucket: acme\n"
        "  endpoint_url: ftp://s3.noname099.xyz\n",
        encoding="utf-8",
    )
    assert load_bindings(kb) == []


# --- client construction ----------------------------------------------------


def test_aws_client_kwargs_keep_the_botocore_defaults():
    binding = parse_s3_binding(name="papers", region="eu-central-1", bucket="acme")
    assert client_kwargs(binding) == {"region_name": "eu-central-1"}


def test_endpoint_client_kwargs_use_sigv4_path_style_and_optional_checksums():
    binding = parse_s3_binding(name="r2", region="", bucket="acme", endpoint_url=R2_ENDPOINT)
    kwargs = client_kwargs(binding)
    assert kwargs["region_name"] == "auto"
    assert kwargs["endpoint_url"] == R2_ENDPOINT
    config = kwargs["config"]
    assert config.signature_version == "s3v4"
    assert config.s3 == {"addressing_style": "path"}
    assert config.request_checksum_calculation == "when_required"
    assert config.response_checksum_validation == "when_required"


class _Sent(Exception):
    def __init__(self, request) -> None:
        super().__init__("request captured")
        self.request = request


def _capture_first_request(client):
    def stop(request, **_):
        raise _Sent(request)

    client.meta.events.register("before-send.s3.*", stop)


@pytest.mark.parametrize(
    ("endpoint", "expected_url"),
    [
        (R2_ENDPOINT, R2_ENDPOINT + "/acme?list-type=2&prefix=docs%2F&encoding-type=url"),
        (LOCAL_ENDPOINT, LOCAL_ENDPOINT + "/acme?list-type=2&prefix=docs%2F&encoding-type=url"),
    ],
)
def test_real_botocore_client_signs_sigv4_for_region_auto_at_the_endpoint(endpoint, expected_url):
    """Build the real client (no network): the first ListObjectsV2 request goes
    path-style to the endpoint and is SigV4-signed for region ``auto``."""
    pytest.importorskip("boto3")
    binding = parse_s3_binding(
        name="r2", region="", bucket="acme", prefix="docs/", endpoint_url=endpoint
    )
    client = S3Backend(binding, "AKIA_TEST", "secret-test")._s3()
    assert client.meta.endpoint_url == endpoint
    assert client.meta.region_name == "auto"
    _capture_first_request(client)
    with pytest.raises(_Sent) as sent:
        client.list_objects_v2(Bucket="acme", Prefix="docs/")
    request = sent.value.request
    assert request.url == expected_url
    authorization = request.headers["Authorization"]
    if isinstance(authorization, bytes):
        authorization = authorization.decode()
    assert authorization.startswith("AWS4-HMAC-SHA256 ")
    assert "/auto/s3/aws4_request" in authorization
    assert "secret-test" not in authorization


def test_real_botocore_aws_client_is_unchanged():
    pytest.importorskip("boto3")
    binding = parse_s3_binding(name="papers", region="us-east-1", bucket="acme", prefix="docs/")
    client = S3Backend(binding, "AKIA_TEST", "secret-test")._s3()
    assert client.meta.endpoint_url == "https://s3.amazonaws.com"
    assert client.meta.region_name == "us-east-1"


# --- R2 change token ----------------------------------------------------------


def test_multipart_etag_is_a_usable_change_token(tmp_path):
    """R2 (like AWS) reports a multipart ETag as ``<md5-of-md5s>-<parts>``."""

    class _Paginator:
        def paginate(self, **kwargs):
            yield {
                "Contents": [
                    {"Key": "docs/big.pdf", "ETag": '"f77dc0eecdebcd774a2a22cb393ad2ff-2"'},
                    {"Key": "docs/small.md", "ETag": '"bce6bf66aeb76c7040fdd5f4eccb78e6"'},
                ]
            }

    class _Client:
        def get_paginator(self, name):
            return _Paginator()

    binding = parse_s3_binding(
        name="r2", region="", bucket="acme", prefix="docs/", endpoint_url=R2_ENDPOINT
    )
    found = S3Backend(binding, "AKIA_TEST", "secret-test", client=_Client()).list_objects()
    assert [item.version for item in found] == [
        "f77dc0eecdebcd774a2a22cb393ad2ff-2",
        "bce6bf66aeb76c7040fdd5f4eccb78e6",
    ]


def test_sync_hands_the_endpoint_binding_to_the_backend(tmp_path):
    kb = _kb(tmp_path)
    upsert_binding(
        kb,
        parse_s3_binding(
            name="r2", region="", bucket="acme", prefix="docs/", endpoint_url=R2_ENDPOINT
        ),
    )
    seen: list[S3Binding] = []

    class _Backend:
        def list_objects(self):
            return [RemoteObject(identity="s3://acme/docs/a.md", name="a.md", version="v1")]

        def download(self, obj, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("# a", encoding="utf-8")

    def backend_for(binding, access, secret):
        seen.append(binding)
        return _Backend()

    outcome = sync_bindings(
        kb,
        add=lambda path, kb_dir, identity: "added",
        backend_for=backend_for,
    )
    assert outcome.exit_code == 0
    assert seen[0].endpoint_url == R2_ENDPOINT
    (view,) = binding_views(kb)
    assert view["location"]["endpoint_url"] == R2_ENDPOINT
    assert view["stale"] is False


# --- CLI and REST -----------------------------------------------------------


def test_cli_adds_an_r2_binding_with_region_auto(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    monkeypatch.chdir(kb)
    runner = CliRunner()
    added = runner.invoke(
        cli,
        [
            "source",
            "add",
            "s3",
            "--name",
            "r2docs",
            "--endpoint-url",
            R2_ENDPOINT,
            "--bucket",
            "acme",
            "--prefix",
            "docs/",
        ],
    )
    assert added.exit_code == 0, added.output
    assert R2_ENDPOINT in added.output
    (bound,) = load_bindings(kb)
    assert (bound.region, bound.endpoint_url) == ("auto", R2_ENDPOINT)
    listed = runner.invoke(cli, ["source", "list"])
    assert f"s3://acme/docs/ at {R2_ENDPOINT}" in listed.output


@pytest.mark.parametrize(
    "endpoint",
    ["ftp://s3.noname099.xyz", R2_ENDPOINT + "/acme", "https://", "https://s3.noname099.xyz:99999"],
)
def test_cli_rejects_a_malformed_endpoint_without_a_traceback(tmp_path, monkeypatch, endpoint):
    kb = _kb(tmp_path)
    monkeypatch.chdir(kb)
    result = CliRunner().invoke(
        cli,
        ["source", "add", "s3", "--name", "bad", "--endpoint-url", endpoint, "--bucket", "acme"],
    )
    assert result.exit_code == 1
    assert result.output.startswith("Error: S3 endpoint URL")
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)
    assert load_bindings(kb) == []


def _api(monkeypatch, kb_dir) -> TestClient:
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    return TestClient(create_app(), base_url="http://localhost")


def test_rest_add_accepts_an_endpoint_and_lists_it(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    client = _api(monkeypatch, kb)
    headers = {"Authorization": "Bearer secret"}
    created = client.post(
        "/api/v1/connectors",
        headers=headers,
        json={
            "kb": "test-kb",
            "name": "r2",
            "provider": "s3",
            "bucket": "acme",
            "prefix": "docs/",
            "endpoint_url": R2_ENDPOINT,
        },
    )
    assert created.status_code == 200, created.text
    (view,) = client.get("/api/v1/connectors", headers=headers, params={"kb": "test-kb"}).json()[
        "connectors"
    ]
    assert view["location"] == {
        "region": "auto",
        "bucket": "acme",
        "prefix": "docs/",
        "endpoint_url": R2_ENDPOINT,
    }
    assert view["description"] == f"s3://acme/docs/ at {R2_ENDPOINT}"


def test_rest_add_rejects_a_malformed_endpoint_with_400(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    client = _api(monkeypatch, kb)
    response = client.post(
        "/api/v1/connectors",
        headers={"Authorization": "Bearer secret"},
        json={
            "kb": "test-kb",
            "name": "bad",
            "provider": "s3",
            "bucket": "acme",
            "endpoint_url": "ftp://s3.noname099.xyz",
        },
    )
    assert response.status_code == 400
    assert "http:// or https://" in response.json()["detail"]
