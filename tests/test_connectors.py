"""Connector store, credentials, sync, and the S3 backend. No live AWS calls."""

from __future__ import annotations

import sys
import threading
import types
from pathlib import Path

import pytest

from openkb.connectors.backend import ProviderError, RemoteObject, TransientError
from openkb.connectors.credentials import resolve_connector_credential
from openkb.connectors.model import S3Binding, parse_s3_binding, s3_object_identity
from openkb.connectors.s3 import S3Backend, _load_boto3
from openkb.connectors.state import (
    LOCK_TIMEOUT_SECONDS,
    KbBusyError,
    SecretInStateError,
    read_state,
    update_state,
)
from openkb.connectors.store import load_bindings, remove_binding, upsert_binding
from openkb.connectors.sync import recover_auth, sync_bindings
from openkb.locks import kb_ingest_lock, kb_ingest_lock_held
from openkb.state import HashRegistry


def _s3_answer(text: str) -> dict:
    """What ``get_object`` returns, as far as the backend reads it."""

    class _Body:
        def iter_chunks(self, chunk_size):
            yield text.encode("utf-8")

        def close(self):
            pass

    return {"Body": _Body(), "ContentLength": len(text.encode("utf-8"))}


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    (kb / "raw").mkdir()
    (kb / "wiki" / "summaries").mkdir()
    return kb


def _binding(**kwargs) -> S3Binding:
    values = {"name": "papers", "region": "us-east-1", "bucket": "acme", "prefix": "docs/"}
    values.update(kwargs)
    return parse_s3_binding(**values)


def _creds(kb: Path) -> None:
    (kb / ".env").write_text(
        "OPENKB_S3_ACCESS_KEY_ID=AKIA_TEST\nOPENKB_S3_SECRET_ACCESS_KEY=secret-test\n",
        encoding="utf-8",
    )


class _Backend:
    def __init__(self, objects: list[RemoteObject], *, download_failures: int = 0) -> None:
        self.objects = objects
        self.download_failures = download_failures
        self.downloads = 0

    def list_objects(self) -> list[RemoteObject]:
        return list(self.objects)

    def download(self, obj: RemoteObject, dest: Path) -> None:
        self.downloads += 1
        if self.downloads <= self.download_failures:
            raise TransientError("slow down")
        dest.write_bytes(b"bytes:" + obj.identity.encode())


def test_credential_order_is_process_then_kb_then_global(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    monkeypatch.setattr("openkb.connectors.credentials.GLOBAL_CONFIG_DIR", global_dir)
    (global_dir / ".env").write_text("OPENKB_S3_ACCESS_KEY_ID=from-global\n", encoding="utf-8")
    (kb / ".env").write_text("OPENKB_S3_ACCESS_KEY_ID=from-kb\n", encoding="utf-8")
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "from-env")

    assert resolve_connector_credential(kb, "OPENKB_S3_ACCESS_KEY_ID") == "from-env"
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID")
    assert resolve_connector_credential(kb, "OPENKB_S3_ACCESS_KEY_ID") == "from-kb"
    (kb / ".env").write_text("", encoding="utf-8")
    assert resolve_connector_credential(kb, "OPENKB_S3_ACCESS_KEY_ID") == "from-global"


def test_replace_clears_state_and_remove_keeps_wiki(tmp_path):
    kb = _kb(tmp_path)
    message = upsert_binding(kb, _binding())
    assert message.startswith("Binding `papers` saved")
    update_state(
        kb,
        "papers",
        {
            "provider": "s3",
            "location": _binding().location(),
            "last_sync_at": "2026-11-05T00:00:00Z",
            "added": 2,
            "skipped": 0,
            "updated": 0,
            "failed": 0,
            "error": None,
        },
    )
    page = kb / "wiki" / "summaries" / "kept.md"
    raw = kb / "raw" / "kept.pdf"
    page.write_text("stay", encoding="utf-8")
    raw.write_bytes(b"stay")

    replaced = upsert_binding(kb, _binding(bucket="other"))
    assert "remain in the wiki" in replaced
    assert "papers" not in read_state(kb)

    removed = remove_binding(kb, "papers")
    assert "remain in the wiki" in removed
    assert load_bindings(kb) == []
    assert page.read_text(encoding="utf-8") == "stay"
    assert raw.read_bytes() == b"stay"


def test_state_refuses_a_credential(tmp_path):
    kb = _kb(tmp_path)
    with pytest.raises(SecretInStateError):
        update_state(
            kb,
            "papers",
            {"error": "leaked secret-test"},
            secrets=["secret-test"],
        )
    assert read_state(kb) == {}


def test_state_refuses_a_credential_with_quotes(tmp_path):
    # json.dumps escapes a double quote inside strings, so a raw substring
    # scan of the serialized document misses this secret (#246).
    secret = "tok" + chr(34) + "-quoted" + chr(34) + "-9"
    kb = _kb(tmp_path)
    with pytest.raises(SecretInStateError):
        update_state(kb, "papers", {"error": "leaked " + secret}, secrets=[secret])
    assert read_state(kb) == {}


def test_state_refuses_a_non_ascii_credential(tmp_path):
    # json.dumps escapes non-ASCII to \\uXXXX by default, so a raw substring
    # scan of the serialized document misses this secret (#246).
    secret = "\u0441\u0435\u043a\u0440\u0435\u0442-\u0442\u043e\u043a\u0435\u043d-7"
    kb = _kb(tmp_path)
    with pytest.raises(SecretInStateError):
        update_state(kb, "papers", {"error": "leaked " + secret}, secrets=[secret])
    assert read_state(kb) == {}


def test_state_write_times_out_while_add_holds_the_lock(tmp_path):
    assert LOCK_TIMEOUT_SECONDS == 30
    kb = _kb(tmp_path)
    started = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with kb_ingest_lock(kb / ".openkb"):
            started.set()
            assert release.wait(timeout=2)

    thread = threading.Thread(target=holder)
    thread.start()
    assert started.wait(timeout=2)
    try:
        with pytest.raises(KbBusyError, match="knowledge base is busy"):
            update_state(
                kb,
                "papers",
                {"provider": "s3", "location": {}, "error": None},
                timeout=0.2,
            )
    finally:
        release.set()
        thread.join(timeout=2)


def test_sync_skips_known_hash_and_updates_same_key(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)
    upsert_binding(kb, _binding(prefix=""))
    identity = s3_object_identity("acme", "docs/a.txt")
    HashRegistry(kb / ".openkb" / "hashes.json").add(
        "old",
        {"doc_name": "a", "path": identity, "name": "a.txt"},
    )
    calls: list[str] = []

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        assert not kb_ingest_lock_held(kb_dir / ".openkb")
        calls.append(identity)
        if path.read_bytes() == b"same":
            return "skipped"
        return "added"

    same = RemoteObject(identity=identity, name="a.txt")
    backend = _Backend([same])
    backend.download = lambda obj, dest: dest.write_bytes(b"same")  # type: ignore[method-assign]
    outcome = sync_bindings(
        kb,
        add=add,
        backend_for=lambda binding, access, secret: backend,
    )
    assert outcome.exit_code == 0
    assert outcome.reports[0].skipped == 1
    assert calls == [identity]

    backend.download = lambda obj, dest: dest.write_bytes(b"new")  # type: ignore[method-assign]
    outcome = sync_bindings(
        kb,
        add=add,
        backend_for=lambda binding, access, secret: backend,
    )
    assert outcome.reports[0].updated == 1
    assert outcome.reports[0].added == 0


def test_new_key_adds_and_one_failure_keeps_the_rest(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)
    upsert_binding(kb, _binding(prefix=""))
    good = RemoteObject(identity="s3://acme/a.txt", name="a.txt")
    bad = RemoteObject(identity="s3://acme/b.txt", name="b.txt")
    noise = RemoteObject(identity="s3://acme/c.bin", name="c.bin")

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        if identity.endswith("b.txt"):
            raise ProviderError("compile failed")
        return "added"

    backend = _Backend([good, bad, noise])
    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    report = outcome.reports[0]
    assert report.added == 1
    assert report.failed == 1
    assert report.skipped == 1
    assert outcome.exit_code == 1


def test_transient_download_retries_then_fails(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)
    upsert_binding(kb, _binding(prefix=""))
    obj = RemoteObject(identity="s3://acme/a.txt", name="a.txt")
    backend = _Backend([obj], download_failures=2)
    outcome = sync_bindings(
        kb,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda *_args: backend,
    )
    assert outcome.exit_code == 0
    assert backend.downloads == 3
    assert outcome.reports[0].added == 1

    backend = _Backend([obj], download_failures=3)
    outcome = sync_bindings(
        kb,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda *_args: backend,
    )
    assert outcome.reports[0].failed == 1
    assert outcome.exit_code == 1


def test_non_interactive_does_not_call_sign_in():
    called: list[str] = []
    with pytest.raises(ProviderError):
        recover_auth(non_interactive=True, sign_in=lambda: called.append("opened"))
    assert called == []


def test_s3_lists_pages_and_empty_prefix_is_the_bucket_root(tmp_path):
    class _Paginator:
        def __init__(self) -> None:
            self.kwargs: dict[str, str] = {}

        def paginate(self, **kwargs):
            self.kwargs = kwargs
            yield {
                "Contents": [{"Key": "notes.txt"}, {"Key": "dir/"}],
                "IsTruncated": True,
                "NextContinuationToken": "page-2",
            }
            yield {"Contents": [{"Key": "sub/paper.pdf"}], "IsTruncated": False}

    class _Client:
        def __init__(self) -> None:
            self.paginator = _Paginator()
            self.downloaded: list[str] = []

        def get_paginator(self, name: str):
            assert name == "list_objects_v2"
            return self.paginator

        def get_object(self, Bucket: str, Key: str) -> dict:
            self.downloaded.append(f"{Bucket}/{Key}")
            return _s3_answer(Key)

    client = _Client()
    binding = _binding(prefix="")
    backend = S3Backend(binding, "a", "b", client=client)
    found = backend.list_objects()
    assert "Prefix" not in client.paginator.kwargs
    assert [item.identity for item in found] == [
        "s3://acme/notes.txt",
        "s3://acme/sub/paper.pdf",
    ]
    out = tmp_path / found[0].name
    backend.download(found[0], out)
    assert out.read_text(encoding="utf-8") == "notes.txt"
    assert client.downloaded == ["acme/notes.txt"]


def test_missing_boto3_names_the_extra(monkeypatch):
    """Always assert the extras hint, with or without boto3 installed.

    ``boto3`` arrives transitively in CI (via litellm), so the naive
    import-or-skip form was dead there (Refs #212). Forcing ``None`` into
    ``sys.modules`` blocks the import in every environment.
    """
    monkeypatch.setitem(sys.modules, "boto3", None)
    with pytest.raises(ProviderError, match=r"openkb\[s3\]"):
        _load_boto3()


# ---------------------------------------------------------------------------
# #206 sync correctness: change detection, deletion propagation, report safety
# ---------------------------------------------------------------------------


def _seeded(kb: Path, monkeypatch, identity: str) -> None:
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)
    upsert_binding(kb, _binding(prefix=""))
    HashRegistry(kb / ".openkb" / "hashes.json").add(
        "old",
        {"doc_name": "a", "path": identity, "name": "a.txt"},
    )


def test_s3_listing_carries_the_etag_as_the_version(tmp_path):
    class _Paginator:
        def paginate(self, **kwargs):
            yield {"Contents": [{"Key": "notes.txt", "ETag": '"etag-1"'}], "IsTruncated": False}

    class _Client:
        def get_paginator(self, name):
            return _Paginator()

    backend = S3Backend(_binding(prefix=""), "a", "b", client=_Client())
    found = backend.list_objects()
    assert [(item.identity, item.version) for item in found] == [("s3://acme/notes.txt", "etag-1")]


def test_sync_downloads_only_when_the_remote_version_changes(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    backend = _Backend([RemoteObject(identity=identity, name="a.txt", version="etag-1")])
    adds: list[str] = []

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        adds.append(identity)
        return "added"

    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    assert outcome.reports[0].updated == 1
    assert backend.downloads == 1

    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    assert outcome.reports[0].skipped == 1
    assert backend.downloads == 1, "an unchanged object must not be downloaded again"
    assert adds == [identity]
    assert read_state(kb)["papers"]["versions"] == {identity: "etag-1"}

    backend.objects = [RemoteObject(identity=identity, name="a.txt", version="etag-2")]
    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    assert outcome.reports[0].updated == 1
    assert backend.downloads == 2
    assert adds == [identity, identity]


def test_partial_compiles_are_retried_even_at_the_same_version(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    backend = _Backend([RemoteObject(identity=identity, name="a.txt", version="etag-1")])

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        return "added_partial"

    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    assert outcome.reports[0].updated == 1
    sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    assert backend.downloads == 2, "a partial compile must be retried, never skipped"


def test_busy_kb_keeps_the_sync_report(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    backend = _Backend([RemoteObject(identity=identity, name="a.txt")])

    def busy(*_args, **_kwargs):
        raise KbBusyError(
            "knowledge base is busy (another `openkb add` or sync is running); "
            "retry when it finishes"
        )

    monkeypatch.setattr("openkb.connectors.sync.update_state", busy)
    outcome = sync_bindings(
        kb,
        add=lambda path, kb_dir, identity: "added",
        backend_for=lambda *_args: backend,
    )
    report = outcome.reports[0]
    assert report.added + report.updated == 1, "the finished work must stay in the report"
    assert report.ok is True
    assert "busy" in (report.error or "")


def test_remote_deletion_removes_the_compiled_document(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    backend = _Backend([RemoteObject(identity=identity, name="a.txt", version="etag-1")])

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        return "added"

    def remove(kb_dir: Path, doc_id: str) -> str:
        removed.append(doc_id)
        return "removed"

    removed: list[str] = []
    sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    backend.objects = []
    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend, remove=remove)
    report = outcome.reports[0]
    assert report.removed == 1
    assert report.failed == 0
    assert removed == [identity]
    assert read_state(kb)["papers"]["versions"] == {}


@pytest.mark.parametrize("second", ["failed", "added_partial", "error"])
def test_a_deletion_after_an_unfinished_update_removes_the_document(tmp_path, monkeypatch, second):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    backend = _Backend([RemoteObject(identity=identity, name="a.txt", version="etag-1")])
    removed: list[str] = []
    status = "added"

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        if status == "error":
            raise RuntimeError("model not available")
        return status

    def remove(kb_dir: Path, doc_id: str) -> str:
        removed.append(doc_id)
        return "removed"

    def sync():
        return sync_bindings(kb, add=add, remove=remove, backend_for=lambda *_args: backend)

    sync()
    status = second
    backend.objects = [RemoteObject(identity=identity, name="a.txt", version="etag-2")]
    sync()
    backend.objects = []
    assert sync().reports[0].removed == 1
    assert removed == [identity]


def test_deletion_runs_the_real_remove_pipeline_by_default(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    (kb / "wiki" / "index.md").write_text("# Knowledge Base Index\n", encoding="utf-8")
    (kb / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
    (kb / "wiki" / "summaries" / "a.md").write_text(
        "---\nsources: []\nbrief: x\n---\n# A\n", encoding="utf-8"
    )
    HashRegistry(kb / ".openkb" / "hashes.json").add(
        "old",
        {"name": "a.txt", "doc_name": "a", "type": "txt", "path": identity},
    )
    backend = _Backend([RemoteObject(identity=identity, name="a.txt", version="etag-1")])

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        return "skipped"

    sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    backend.objects = []
    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: backend)
    assert outcome.reports[0].removed == 1
    assert HashRegistry(kb / ".openkb" / "hashes.json").get("old") is None
    assert not (kb / "wiki" / "summaries" / "a.md").exists()


def test_versions_survive_a_failed_listing(tmp_path, monkeypatch):
    kb = _kb(tmp_path)
    _creds(kb)
    identity = s3_object_identity("acme", "docs/a.txt")
    _seeded(kb, monkeypatch, identity)
    backend = _Backend([RemoteObject(identity=identity, name="a.txt", version="etag-1")])

    def add(path: Path, kb_dir: Path, identity: str) -> str:
        return "added"

    sync_bindings(kb, add=add, backend_for=lambda *_args: backend)

    class _Broken:
        def list_objects(self):
            raise TransientError("listing gone")

        def download(self, obj, dest):  # pragma: no cover - never reached
            raise AssertionError("no download expected")

    outcome = sync_bindings(kb, add=add, backend_for=lambda *_args: _Broken())
    assert outcome.reports[0].ok is False
    assert "listing gone" in (outcome.reports[0].error or "")
    assert read_state(kb)["papers"]["versions"] == {identity: "etag-1"}


def _fake_boto3(monkeypatch, client_factory) -> None:
    """Put a stub ``boto3`` module into ``sys.modules`` (Refs #212)."""
    stub = types.ModuleType("boto3")
    stub.client = client_factory
    monkeypatch.setitem(sys.modules, "boto3", stub)


def _fake_botocore(monkeypatch) -> types.ModuleType:
    """Put a stub ``botocore.exceptions`` module into ``sys.modules``."""
    exceptions = types.ModuleType("botocore.exceptions")

    class BotoCoreError(Exception):
        pass

    class ClientError(Exception):
        def __init__(self, code: str, status: int) -> None:
            super().__init__(code)
            self.response = {
                "Error": {"Code": code},
                "ResponseMetadata": {"HTTPStatusCode": status},
            }

    exceptions.BotoCoreError = BotoCoreError
    exceptions.ClientError = ClientError
    botocore = types.ModuleType("botocore")
    botocore.__path__ = []
    botocore.exceptions = exceptions
    monkeypatch.setitem(sys.modules, "botocore", botocore)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", exceptions)
    return exceptions


def test_s3_stub_boto3_runs_the_sdk_client_path(tmp_path, monkeypatch):
    """Refs #212: build ``S3Backend`` with NO injected client and a stub
    ``boto3`` in ``sys.modules``, so the boto3 branch of ``S3Backend._s3``
    constructs the SDK client with the bound credentials, paginates the
    listing, and downloads to ``dest``."""
    calls: dict = {}

    class _Paginator:
        def paginate(self, **kwargs):
            calls["paginate"] = kwargs
            yield {
                "Contents": [{"Key": "docs/notes.txt"}, {"Key": "docs/dir/"}],
                "IsTruncated": True,
                "NextContinuationToken": "page-2",
            }
            yield {"Contents": [{"Key": "docs/sub/paper.pdf"}], "IsTruncated": False}

    class _Client:
        def get_paginator(self, name: str):
            calls["operation"] = name
            return _Paginator()

        def get_object(self, Bucket: str, Key: str) -> dict:
            calls["download"] = (Bucket, Key)
            return _s3_answer(Key)

    def client_factory(service_name: str, **kwargs):
        constructions = calls.setdefault("constructions", [])
        constructions.append((service_name, dict(kwargs)))
        return _Client()

    _fake_boto3(monkeypatch, client_factory)
    backend = S3Backend(_binding(prefix="docs/"), "AKIA_TEST", "secret-test")
    found = backend.list_objects()

    assert calls["operation"] == "list_objects_v2"
    assert calls["paginate"] == {"Bucket": "acme", "Prefix": "docs/"}
    service_name, kwargs = calls["constructions"][0]
    assert service_name == "s3"
    assert kwargs.get("region_name") == "us-east-1"
    assert kwargs.get("aws_access_key_id") == "AKIA_TEST"
    assert kwargs.get("aws_secret_access_key") == "secret-test"
    assert [item.identity for item in found] == [
        "s3://acme/docs/notes.txt",
        "s3://acme/docs/sub/paper.pdf",
    ]

    out = tmp_path / "notes.txt"
    backend.download(found[0], out)
    assert calls["download"] == ("acme", "docs/notes.txt")
    assert out.read_text(encoding="utf-8") == "docs/notes.txt"
    # every _s3() call takes the boto3 branch — the client is not cached
    assert len(calls["constructions"]) == 2


def test_s3_stub_boto3_translates_sdk_errors(tmp_path, monkeypatch):
    """Refs #212: throttling/5xx codes and timeout-ish names map to
    ``TransientError``; everything else maps to ``ProviderError``."""
    exceptions = _fake_botocore(monkeypatch)

    class _ConnectTimeout(exceptions.BotoCoreError):
        pass

    boom: list[BaseException] = []

    class _Client:
        def get_object(self, Bucket: str, Key: str) -> dict:
            raise boom[0]

    _fake_boto3(monkeypatch, lambda *args, **kwargs: _Client())
    backend = S3Backend(_binding(), "AKIA_TEST", "secret-test")
    obj = RemoteObject(identity="s3://acme/docs/a.txt", name="a.txt")
    out = tmp_path / "a.txt"
    cases = [
        (exceptions.ClientError("SlowDown", 503), TransientError, "SlowDown"),
        (exceptions.ClientError("NoSuchBucket", 500), TransientError, "transient error"),
        # The error code alone decides when the HTTP status is not a 5xx/429
        # (real S3 answers RequestTimeout with 400). Without these a mutant
        # dropping any name from _TRANSIENT_CODES survived (#389).
        (exceptions.ClientError("SlowDown", 400), TransientError, "SlowDown"),
        (exceptions.ClientError("RequestTimeout", 400), TransientError, "RequestTimeout"),
        (exceptions.ClientError("Throttling", 400), TransientError, "Throttling"),
        (
            exceptions.ClientError("RequestTimeoutException", 400),
            TransientError,
            "RequestTimeoutException",
        ),
        (exceptions.ClientError("InvalidRequest", 400), ProviderError, "InvalidRequest"),
        (_ConnectTimeout(), TransientError, "transient error"),
        (exceptions.ClientError("AccessDenied", 403), ProviderError, "AccessDenied"),
        (exceptions.BotoCoreError(), ProviderError, "BotoCoreError"),
    ]
    for exc, expected, match in cases:
        boom[:] = [exc]
        with pytest.raises(expected, match=match):
            backend.download(obj, out)


def test_a_sync_without_a_word_about_the_model_settings_is_refused(tmp_path):
    """Forgotten in a new route, it would change the settings of the whole server (#877)."""
    with pytest.raises(TypeError, match="bundle"):
        sync_bindings(_kb(tmp_path))


def test_sync_end_to_end_ingests_through_the_real_add_pipeline(tmp_path, monkeypatch):
    """Refs #212: no ``add=`` and no backend hooks — sync downloads through the
    stub SDK and runs the real ``sync._add_file`` -> ``add_single_file``
    pipeline. Only the LLM compile and the key bootstrap are patched; the
    conversion, locks, state entry and hash registry write stay real."""

    async def compile_noop(*args, **kwargs):
        return None

    kb = _kb(tmp_path)
    for extra in ("sources", "concepts", "reports"):
        (kb / "wiki" / extra).mkdir(exist_ok=True)
    (kb / "wiki" / "sources" / "images").mkdir(exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    _creds(kb)
    monkeypatch.delenv("OPENKB_S3_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OPENKB_S3_SECRET_ACCESS_KEY", raising=False)
    upsert_binding(kb, _binding(prefix="docs/"))

    class _Paginator:
        def paginate(self, **kwargs):
            yield {"Contents": [{"Key": "docs/notes.md"}], "IsTruncated": False}

    class _Client:
        def get_paginator(self, name: str):
            return _Paginator()

        def get_object(self, Bucket: str, Key: str) -> dict:
            return _s3_answer("# Notes\n\nBody")

    _fake_boto3(monkeypatch, lambda *args, **kwargs: _Client())
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_noop)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)

    outcome = sync_bindings(kb, bundle=None)

    report = outcome.reports[0]
    assert (report.ok, report.added, report.skipped, report.updated, report.failed) == (
        True,
        1,
        0,
        0,
        0,
    )
    assert outcome.exit_code == 0
    state = read_state(kb)["papers"]
    assert state["added"] == 1
    assert state["skipped"] == 0
    assert state["failed"] == 0
    assert state["error"] is None
    assert state["last_sync_at"]
    entry = HashRegistry(kb / ".openkb" / "hashes.json").get_by_path("s3://acme/docs/notes.md")
    assert entry is not None
    assert entry["name"] == "notes.md"
    assert entry["doc_name"] == "notes"
