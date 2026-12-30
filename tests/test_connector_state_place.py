"""The state of a source counts for one place, and names in it are no secrets (#1096, #1099)."""

from __future__ import annotations

import os

import pytest
from s3_test_server import S3TestServer, add_document, documents, make_kb, remove_document

from openkb.connectors.model import parse_s3_binding
from openkb.connectors.state import SecretInStateError, read_state, update_state
from openkb.connectors.store import config_path, remove_binding, upsert_binding
from openkb.connectors.sync import binding_views, sync_bindings

pytest.importorskip("boto3")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("AWS_", "OPENKB_S3_")) or name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setattr("boto3.DEFAULT_SESSION", None)


@pytest.fixture
def server():
    made = S3TestServer({"x/a.md": b"ONE", "x/c.md": b"THREE", "y/b.md": b"TWO"})
    yield made
    made.close()


@pytest.fixture
def kb(tmp_path):
    return make_kb(tmp_path)


def _bind(kb, server, prefix="", bucket="docs", name="n"):
    fields = {"name": name, "region": "", "bucket": bucket, "prefix": prefix}
    return upsert_binding(kb, parse_s3_binding(**fields, endpoint_url=server.url))


def _sync(kb):
    (report,) = sync_bindings(kb, add=add_document, remove=remove_document).reports
    return report


def _names(kb) -> list[str]:
    return sorted(identity.removeprefix("s3://docs/") for identity in documents(kb))


def test_a_prefix_changed_by_hand_removes_nothing(kb, server):
    _bind(kb, server, "x/")
    _sync(kb)
    text = config_path(kb).read_text(encoding="utf-8")
    config_path(kb).write_text(text.replace("prefix: x/", "prefix: y/"), encoding="utf-8")

    report = _sync(kb)

    assert (report.added, report.removed) == (1, 0)
    assert _names(kb) == ["x/a.md", "x/c.md", "y/b.md"]
    del server.objects["y/b.md"]  # in the new place a deletion counts again
    assert _sync(kb).removed == 1
    assert _names(kb) == ["x/a.md", "x/c.md"]


@pytest.mark.parametrize("change", ["another prefix", "removed", "removed and added again"])
def test_a_source_changed_during_its_sync(kb, server, change):
    """``source add`` and ``source remove`` promise that the documents remain."""
    _bind(kb, server, "x/")

    def answer(_server, parts, _query):
        if parts.path.endswith("c.md"):
            server.answer = None
            if change.startswith("removed"):
                assert "remain in the wiki" in remove_binding(kb, "n")
            if change != "removed":
                _bind(kb, server, "y/")
        return None

    server.answer = answer
    _sync(kb)
    assert read_state(kb) == {}

    if change == "removed":
        _bind(kb, server, "y/")
    assert _sync(kb).removed == 0
    assert _names(kb) == ["x/a.md", "x/c.md", "y/b.md"]


@pytest.mark.parametrize(
    ("key", "bucket"), [("minio", "minio-docs"), ("admin", "docs"), ("source-a", "docs")]
)
def test_a_short_key_in_a_name_does_not_stop_the_sync(kb, server, key, bucket):
    text = f"OPENKB_S3_ACCESS_KEY_ID={key}\nOPENKB_S3_SECRET_ACCESS_KEY=long-secret\n"
    (kb / ".env").write_text(text, encoding="utf-8")
    server.objects = {"how-to-admin.md": b"ONE", "other.md": b"TWO"}
    _bind(kb, server, bucket=bucket, name="source-a")

    report = _sync(kb)
    assert (report.ok, report.added, report.error) == (True, 2, None)
    server.requests.clear()
    assert _sync(kb).skipped == 2
    assert not [line for line in server.requests if ".md" in line]  # nothing is loaded again
    del server.objects["how-to-admin.md"]
    assert _sync(kb).removed == 1


def test_a_key_in_an_error_is_still_refused(kb):
    row = {"provider": "s3", "versions": {"s3://minio/a": "1"}}
    update_state(kb, "n", row, secrets=["minio"])
    with pytest.raises(SecretInStateError):
        update_state(kb, "n", {**row, "error": "wrong key minio"}, secrets=["minio"])
    assert read_state(kb) == {"n": row}


def test_an_old_error_of_one_source_does_not_stop_the_others(kb):
    update_state(kb, "old", {"error": "wrong key minio"})
    update_state(kb, "n", {"error": None}, secrets=["minio"])
    assert set(read_state(kb)) == {"old", "n"}


def test_a_mistyped_address_does_not_lose_the_state(kb, server):
    _bind(kb, server)
    _sync(kb)
    right = config_path(kb).read_text(encoding="utf-8")
    config_path(kb).write_text(right.replace(str(server.port), "1"), encoding="utf-8")
    assert not _sync(kb).ok
    assert binding_views(kb)[0]["stale"] is True

    config_path(kb).write_text(right, encoding="utf-8")
    del server.objects["y/b.md"]
    assert _sync(kb).removed == 1
