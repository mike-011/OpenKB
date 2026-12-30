"""Live S3 sync against Cloudflare R2 (#39).

Runs only when asked for explicitly (`pytest -m live tests/live`, see
.github/workflows/live-s3-r2.yml) and skips when the R2 settings are absent,
for example on a fork pull request. The token is read-only: the test only
lists and downloads.

Settings, all from the environment (nothing is stored in git):

* `OPENKB_S3_ACCESS_KEY_ID` / `OPENKB_S3_SECRET_ACCESS_KEY`: the read-only keys;
* `OPENKB_S3_ENDPOINT_URL`: the R2 S3 endpoint;
* `OPENKB_S3_BUCKET`: the bucket holding the fixture under `test-data/`.

The objects under `test-data/` must match MANIFEST below exactly: any added,
removed or resized object there turns three tests red. Every object is below
boto3's 8 MB multipart threshold, so the ranged download is not covered here.
Setup and the secrets: docs/live-s3-r2.md.

The binding goes through the real CLI (`openkb source add s3 --endpoint-url`).
Each sync runs the real `sync_bindings` and `S3Backend`; only the compile
step, which needs an LLM, is replaced by a stub that keeps the downloaded
bytes, so the downloaded sizes can be checked.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import pytest
from click.testing import CliRunner

from openkb.cli import SUPPORTED_EXTENSIONS, cli
from openkb.connectors.model import S3Binding, parse_s3_endpoint
from openkb.connectors.store import load_bindings
from openkb.connectors.sync import BindingReport, sync_bindings
from openkb.state import HashRegistry

pytestmark = pytest.mark.live

PREFIX = "test-data/"
BINDING_NAME = "r2-live"

# The fixture uploaded to the R2 bucket under PREFIX: path -> size in bytes.
# LICENSE has no supported extension and is skipped by the sync.
MANIFEST: dict[str, int] = {
    "examples/docs/attention-is-all-you-need.pdf": 2215244,
    "rag-multi-corpus/LICENSE": 1087,
    "rag-multi-corpus/servicing_details.docx": 11267,
    "rag-multi-corpus/software_upgrade_policy.html": 4855,
    "rag-multi-corpus/warranty_and_service.md": 3627,
    "unlp-2026/4e779acee13fa6e0763fb33d1c83030b8e6ea33d.pdf": 38178,
    "unlp-2026/61990b93694d93444332fc6fa6a0f837ee312bdb.pdf": 361479,
    "unlp-2026/67bfbcbe3cfd8f845785a8664b9b73b6b4751d72.pdf": 29506,
    "unlp-2026/986dbec74e7ac870dfcf8b14337b301227c61238.pdf": 28017,
    "unlp-2026/b0e35f26831baa753925da047ca36d318a100825.pdf": 32308,
}
_REQUIRED_ENV = (
    "OPENKB_S3_ACCESS_KEY_ID",
    "OPENKB_S3_SECRET_ACCESS_KEY",
    "OPENKB_S3_ENDPOINT_URL",
    "OPENKB_S3_BUCKET",
)


def _supported(path: str) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


SUPPORTED = {path: size for path, size in MANIFEST.items() if _supported(path)}
UNSUPPORTED = sorted(path for path in MANIFEST if not _supported(path))


@dataclass(frozen=True)
class R2Settings:
    endpoint_url: str
    bucket: str
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)


@pytest.fixture(scope="module")
def r2() -> R2Settings:
    missing = [name for name in _REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        pytest.skip("R2 live test settings missing: " + ", ".join(missing))
    pytest.importorskip("boto3", reason="install the s3 extra: uv sync --extra s3")
    return R2Settings(
        endpoint_url=os.environ["OPENKB_S3_ENDPOINT_URL"],
        bucket=os.environ["OPENKB_S3_BUCKET"],
        access_key=os.environ["OPENKB_S3_ACCESS_KEY_ID"],
        secret_key=os.environ["OPENKB_S3_SECRET_ACCESS_KEY"],
    )


@dataclass
class LiveRun:
    kb: Path
    bucket: str
    downloaded: dict[str, Path] = field(default_factory=dict)
    reports: list[BindingReport] = field(default_factory=list)

    def sync(self) -> BindingReport:
        def add(path: Path, kb_dir: Path, identity: str) -> str:
            data = path.read_bytes()
            target = self.kb / "downloaded" / identity
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
            for meta in list(registry.all_entries().values()):
                if meta.get("path") == identity:
                    registry.remove_by_doc_name(str(meta["doc_name"]))
            digest = hashlib.sha256(data).hexdigest()
            registry.add(
                digest, {"path": identity, "doc_name": quote(identity, safe=""), "name": path.name}
            )
            self.downloaded[identity] = target
            return "added"

        def remove(kb_dir: Path, doc_id: str) -> str:
            registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
            for meta in registry.all_entries().values():
                if doc_id in (meta["doc_name"], meta["path"]):
                    registry.remove_by_doc_name(str(meta["doc_name"]))
            return "removed"

        outcome = sync_bindings(
            self.kb, name=BINDING_NAME, non_interactive=True, add=add, remove=remove
        )
        (report,) = outcome.reports
        self.reports.append(report)
        return report

    def relative(self, identity: str) -> str:
        return identity.removeprefix(f"s3://{self.bucket}/{PREFIX}")


@pytest.fixture(scope="module")
def live_run(r2: R2Settings, tmp_path_factory: pytest.TempPathFactory) -> LiveRun:
    kb = tmp_path_factory.mktemp("r2-live-kb")
    (kb / ".openkb").mkdir()
    # A knowledge base is a folder with this file (#638).
    (kb / ".openkb" / "config.yaml").touch()
    (kb / "wiki").mkdir()
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    added = CliRunner().invoke(
        cli,
        [
            "--kb-dir",
            str(kb),
            "source",
            "add",
            "s3",
            "--name",
            BINDING_NAME,
            "--endpoint-url",
            r2.endpoint_url,
            "--bucket",
            r2.bucket,
            "--prefix",
            PREFIX,
        ],
    )
    assert added.exit_code == 0, f"source add failed: {added.output}"
    run = LiveRun(kb=kb, bucket=r2.bucket)
    run.sync()
    run.sync()
    return run


def test_binding_uses_the_endpoint_and_region_auto(live_run: LiveRun, r2: R2Settings) -> None:
    (binding,) = load_bindings(live_run.kb)
    assert isinstance(binding, S3Binding)
    # Saved normalized: a trailing slash in the setting is dropped.
    assert binding.endpoint_url == parse_s3_endpoint(r2.endpoint_url)
    assert binding.region == "auto"
    assert binding.prefix == PREFIX


def test_first_sync_adds_every_supported_file(live_run: LiveRun) -> None:
    first = live_run.reports[0]
    assert first.ok, f"first sync failed: {first.error}"
    assert first.failed == 0
    assert first.added == len(SUPPORTED)
    assert first.skipped == len(UNSUPPORTED)
    assert (first.updated, first.removed) == (0, 0)


def test_downloaded_files_have_the_manifest_sizes(live_run: LiveRun) -> None:
    sizes = {
        live_run.relative(identity): path.stat().st_size
        for identity, path in live_run.downloaded.items()
    }
    assert sizes == SUPPORTED
    for unsupported in UNSUPPORTED:
        assert unsupported not in sizes


def test_second_sync_skips_everything_unchanged(live_run: LiveRun) -> None:
    second = live_run.reports[1]
    assert second.ok, f"second sync failed: {second.error}"
    assert (second.added, second.updated, second.removed, second.failed) == (0, 0, 0, 0)
    assert second.skipped == len(MANIFEST)


def test_no_credential_is_written_to_the_kb_state(live_run: LiveRun, r2: R2Settings) -> None:
    secrets = [r2.access_key.encode(), r2.secret_key.encode()]
    leaked = []
    for path in sorted((live_run.kb / ".openkb").rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            if any(secret in data for secret in secrets):
                leaked.append(str(path.relative_to(live_run.kb)))
    assert not leaked, f"a credential value was written to: {leaked}"
