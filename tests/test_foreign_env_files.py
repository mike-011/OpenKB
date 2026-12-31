"""A ``.env`` that is not ours must not decide where the key goes (#672).

``litellm`` looks for a ``.env`` above its own folder and ``pageindex`` for one in
or above the current folder, both when they are imported. These tests run the real
command line and the real server in a child process.
"""

from __future__ import annotations

import http.client
import importlib.util
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from openkb.envfile import load_env_file

_KEY = "made-up-kb-key"
_DROPPED = ("PYTHON_DOTENV_DISABLED", "LITELLM_MODE", "OPENAI_API_BASE", "OPENAI_BASE_URL")


def _child_env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _DROPPED and not k.endswith("_API_KEY") and not k.startswith("OPENKB_")
    }
    # The child runs in another folder: name the code under test.
    root = str(Path(__file__).resolve().parents[1])
    return {**env, "HOME": str(home), "PYTHONPATH": root, "NO_PROXY": "*", **extra}


def _venv_inside(project: Path) -> str:
    """A package folder below ``project``, as with a ``.venv`` in a checkout."""
    site = project / ".venv" / "site"
    site.mkdir(parents=True)
    for name in ("litellm", "openkb"):
        spec = importlib.util.find_spec(name)
        assert spec is not None and spec.origin is not None
        (site / name).symlink_to(Path(spec.origin).parent, target_is_directory=True)
    return str(site)


class _Provider:
    """A fake provider that refuses every request and keeps the key it was sent."""

    def __init__(self) -> None:
        self.keys: list[str | None] = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                provider.keys.append(self.headers.get("Authorization"))
                body = b'{"error": {"message": "no", "type": "invalid_request_error"}}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def providers():
    pair = (_Provider(), _Provider())
    yield pair
    for provider in pair:
        provider.close()


def _query(tmp_path: Path, own_url: str, cwd: Path, **env: str) -> None:
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-5.4-mini\n", encoding="utf-8")
    (kb / "wiki").mkdir()
    (kb / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
    (kb / ".env").write_text(f"LLM_API_KEY={_KEY}\nOPENAI_API_BASE={own_url}\n", encoding="utf-8")
    script = tmp_path / "openkb-command.py"  # as the installed command: not ``python -c``
    script.write_text("from openkb.cli import cli\ncli()\n", encoding="utf-8")
    subprocess.run(
        [sys.executable, str(script), "--kb-dir", str(kb), "query", "What is it?"],
        cwd=cwd,
        env=_child_env(tmp_path, **env),
        capture_output=True,
        timeout=120,
    )


@pytest.mark.parametrize("layout", ["above the packages", "current folder", "above the current"])
def test_the_key_goes_only_to_the_address_of_the_knowledge_base(tmp_path, providers, layout):
    own, foreign = providers
    project = tmp_path / "project"
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    env = {}
    if layout == "above the packages":
        env["PYTHONPATH"] = _venv_inside(project)
    else:
        project.mkdir()
        cwd = project if layout == "current folder" else project / "sub"
        cwd.mkdir(exist_ok=True)
    (project / ".env").write_text(f"OPENAI_API_BASE={foreign.url}\n", encoding="utf-8")

    _query(tmp_path, own.url, cwd, **env)

    assert foreign.keys == []
    assert own.keys and set(own.keys) == {f"Bearer {_KEY}"}


def test_an_address_in_the_shell_still_wins(tmp_path, providers):
    own, shell = providers
    _query(tmp_path, own.url, tmp_path, OPENAI_API_BASE=shell.url)
    assert own.keys == []
    assert shell.keys and set(shell.keys) == {f"Bearer {_KEY}"}


def test_own_files_are_read_although_the_libraries_may_not(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("OPENKB_PROBE_A", "shell")
    monkeypatch.setenv("OPENKB_PROBE_B", "")  # so that the test removes it at the end
    monkeypatch.delenv("OPENKB_PROBE_B")
    path = tmp_path / ".env"
    path.write_text(
        "OPENKB_PROBE_A=file\nexport OPENKB_PROBE_B='${OPENKB_PROBE_A} б'\n", encoding="utf-8"
    )

    load_env_file(path)
    load_env_file(tmp_path / "missing.env")

    assert os.environ["OPENKB_PROBE_A"] == "shell"
    assert os.environ["OPENKB_PROBE_B"] == "shell б"


def _start_server(tmp_path: Path, cwd: Path, **env: str) -> tuple[int, str]:
    """Start the real server; return the answer to a request without a token and its log."""
    log = tmp_path / "server.log"
    with log.open("w", encoding="utf-8") as out:
        server = subprocess.Popen(
            [sys.executable, "-m", "openkb.api", "--port", "0"],
            cwd=cwd,
            env=_child_env(tmp_path, **env),
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        for _ in range(600):
            text = log.read_text(encoding="utf-8")
            assert server.poll() is None, text
            # The server chooses the port. One chosen here could be taken by a parallel test.
            if started := re.search(r"running on http://127\.0\.0\.1:(\d+)", text):
                connection = http.client.HTTPConnection("127.0.0.1", int(started[1]), timeout=10)
                connection.request("GET", "/api/v1/kbs")
                return connection.getresponse().status, log.read_text(encoding="utf-8")
            time.sleep(0.1)
        raise AssertionError("the server did not start: " + log.read_text(encoding="utf-8"))
    finally:
        server.terminate()
        server.wait(timeout=30)


def test_the_server_names_a_token_file_that_it_does_not_read(tmp_path):
    project = tmp_path / "project"
    site = _venv_inside(project)
    text = "OPENKB_API_TOKEN=made-up-token\nOPENKB_ALLOWED_HOSTS=made-up.example\n"
    (project / ".env").write_text(text, encoding="utf-8")
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()

    status, log = _start_server(tmp_path, cwd, PYTHONPATH=site)

    assert status == 200  # no token: open, as without the file, but it is said
    assert f"{project / '.env'} has OPENKB_API_TOKEN, but this file is NOT read" in log
    assert f"{project / '.env'} has OPENKB_ALLOWED_HOSTS, but this file is NOT read" in log
    assert str(cwd / ".env") in log  # where the settings belong
    assert "made-up" not in log.replace(str(tmp_path), "")


def test_the_server_names_other_settings_that_it_does_not_read(tmp_path, monkeypatch, caplog):
    """In the environment or in the file of the start folder they work: no warning (#877)."""
    from openkb import config
    from openkb.api_security import warn_unread_settings

    text = "OPENKB_KB_ROOT=/made-up\nLLM_API_KEY=made-up-key\nOPENKB_API_TOKEN=t\nOTHER=x\n"
    text += "OPENKB_S3_ACCESS_KEY_ID=made-up-id\n"
    (tmp_path / ".env").write_text(text, encoding="utf-8")
    config.GLOBAL_CONFIG_DIR.mkdir(parents=True)
    models = "LLM_API_KEY=k\nOPENKB_LOCAL_AUTODETECT=0\n"
    (config.GLOBAL_CONFIG_DIR / ".env").write_text(models, encoding="utf-8")
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    monkeypatch.delenv("OPENKB_KB_ROOT", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    warn_unread_settings()

    (line,) = [r.getMessage() for r in caplog.records if str(tmp_path / ".env") in r.getMessage()]
    assert line.startswith(f"{tmp_path / '.env'} has OPENKB_KB_ROOT, LLM_API_KEY, OPENKB_S3_")
    assert "made-up" not in line
    # The settings for the models in the global file are read, so that file is not named.
    assert str(config.GLOBAL_CONFIG_DIR / ".env") not in caplog.text

    caplog.clear()
    (tmp_path / ".openkb" / "skills").mkdir(parents=True)  # a home folder with skills only
    warn_unread_settings()
    assert "LLM_API_KEY" in caplog.text

    caplog.clear()
    (tmp_path / "wiki").mkdir()  # a knowledge base: its own requests and sources use the keys
    warn_unread_settings()
    (line,) = [r.getMessage() for r in caplog.records if str(tmp_path / ".env") in r.getMessage()]
    assert line.startswith(f"{tmp_path / '.env'} has OPENKB_KB_ROOT, but")

    caplog.clear()
    monkeypatch.setenv("OPENKB_KB_ROOT", "/used")
    monkeypatch.setenv("LLM_API_KEY", "used")
    warn_unread_settings()
    assert str(tmp_path / ".env") not in caplog.text


def test_the_server_takes_the_token_of_the_folder_it_starts_in(tmp_path):
    (tmp_path / ".env").write_text("OPENKB_API_TOKEN=made-up-token\n", encoding="utf-8")

    status, log = _start_server(tmp_path, tmp_path)

    assert status == 401
    assert "OPENKB_API_TOKEN" not in log


def test_refusal_to_listen_names_the_token_file_too(tmp_path, monkeypatch, caplog):
    from openkb.api_security import ensure_safe_bind

    (tmp_path / ".env").write_text("OPENKB_API_TOKEN=made-up-token\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)

    with pytest.raises(SystemExit):
        ensure_safe_bind("0.0.0.0")

    assert f"{tmp_path / '.env'} has OPENKB_API_TOKEN" in caplog.text
    assert "made-up-token" not in caplog.text


def test_token_in_the_global_env_file_is_named(tmp_path, monkeypatch):
    from openkb import api_security, config

    monkeypatch.chdir(tmp_path)
    config.GLOBAL_CONFIG_DIR.mkdir(parents=True)
    path = config.GLOBAL_CONFIG_DIR / ".env"
    path.write_text("OPENKB_API_TOKEN=made-up-token\n", encoding="utf-8")
    assert path in api_security.unread_token_files()

    path.write_text("LLM_API_KEY=made-up\nOPENKB_API_TOKEN=\n", encoding="utf-8")
    assert path not in api_security.unread_token_files()
