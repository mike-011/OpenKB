"""A key that OpenKB CE writes to ``.env`` is read back unchanged (#964).

``openkb init`` and init over REST wrote the value without quotes. Of a key
``abc #def`` only ``abc`` was left.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import cli, initialize_kb
from openkb.config import resolve_credential_bundle
from openkb.connectors.credentials import s3_credentials
from openkb.connectors.oauth import save_refresh_token
from openkb.envfile import merge_env_file

VALUES = {
    "plain": "sk-abc_123",
    "comment": "abc #def",
    "starts with a comment": "#abc",
    "single quotes": "a'b'",
    "quoted as a whole": "'abc'",
    "opening quote": "'q",
    "double quotes": '"abc"',
    "dollar": "a$HOME$b",
    "open brace": "a${b",
    "backslashes": "a\\nb\\\\c",
    "backslash at the end": "abc\\",
    "backslash and quote": "a\\'b",
    "equals sign": "a=b=",
    "spaces inside": "a  b\tc",
    "not ASCII": "ключ",
}
values = pytest.mark.parametrize("value", VALUES.values(), ids=VALUES)

REFUSED = {
    "expansion": ("a${HOME}b", "${...}"),
    "null character": ("a\0b", "null character"),
}


@pytest.fixture(autouse=True)
def _no_ambient_values(monkeypatch, tmp_path):
    for name in ("LLM_API_KEY", "OPENAI_API_BASE", "OPENAI_API_KEY", "OPENKB_KB_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)


def _init(folder: Path, key: str):
    """``openkb init`` with the key on the standard input."""
    folder.mkdir()
    return CliRunner().invoke(cli, ["--kb-dir", str(folder), "init"], input=f"{key}\n")


def _is_private(folder: Path) -> bool:
    return stat.S_IMODE((folder / ".env").stat().st_mode) == 0o600


@values
def test_openkb_init(tmp_path, value):
    result = _init(tmp_path / "kb", value)
    assert result.exit_code == 0, result.output
    assert resolve_credential_bundle(tmp_path / "kb").api_key == value
    assert _is_private(tmp_path / "kb")


@values
def test_init_over_rest(tmp_path, value):
    client = TestClient(create_app(), base_url="http://localhost")
    kb = tmp_path / "kb"
    body = {"kb": "k", "path": str(kb), "api_key": value, "openai_api_base": value}
    answer = client.post("/api/v1/init", json=body)
    assert answer.status_code == 200, answer.text
    bundle = resolve_credential_bundle(kb)
    assert (bundle.api_key, bundle.base_url) == (value, value)
    assert _is_private(kb)


@values
def test_the_settings_after_init(tmp_path, value):
    """The second writer must read and keep the lines of the first one."""
    client = TestClient(create_app(), base_url="http://localhost")
    kb = tmp_path / "kb"
    client.post("/api/v1/init", json={"kb": "k", "path": str(kb), "api_key": value})
    change = {"kb": "k", "openai_api_base": "https://example.invalid/v1"}
    assert client.patch("/api/v1/kb/config", json=change).status_code == 200
    assert resolve_credential_bundle(kb).api_key == value


@values
def test_connector_secrets(kb_dir, monkeypatch, value):
    for name in ("OPENKB_S3_ACCESS_KEY_ID", "OPENKB_S3_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name, raising=False)
    save_refresh_token(kb_dir, "OPENKB_S3_ACCESS_KEY_ID", value)
    save_refresh_token(kb_dir, "OPENKB_S3_SECRET_ACCESS_KEY", value)
    assert s3_credentials(kb_dir) == (value, value)


@pytest.mark.parametrize(("value", "reason"), REFUSED.values(), ids=REFUSED)
def test_a_value_that_would_not_come_back_creates_nothing(tmp_path, value, reason):
    result = _init(tmp_path / "kb", value)
    assert result.exit_code == 1
    assert reason in result.output and value not in result.output
    assert list((tmp_path / "kb").iterdir()) == []

    with pytest.raises(ValueError, match="LLM_API_KEY"):
        initialize_kb(tmp_path / "other", api_key=value)
    assert not (tmp_path / "other").exists()


@pytest.mark.parametrize("value", ["a\nB=1", "a\0b", "a${B}c", "\ud800"])
def test_the_writer_refuses_and_does_not_show_the_value(tmp_path, value):
    path = tmp_path / ".env"
    with pytest.raises(ValueError, match="env value for KEY must") as refused:
        merge_env_file(path, {"KEY": value})
    assert value not in str(refused.value)
    assert not path.exists()
