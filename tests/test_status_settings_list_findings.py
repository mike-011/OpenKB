"""Four small findings in status, settings and the list of knowledge bases (#672)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import openkb
from openkb import config
from openkb.api_kbs import _kb_list_item
from openkb.cli import get_kb_status, print_status


def _make_kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    return kb


def test_status_counts_the_source_of_a_long_document(tmp_path, capsys):
    kb = _make_kb(tmp_path)
    (kb / "wiki" / "sources").mkdir()
    (kb / "wiki" / "sources" / "long.json").write_text("[]", encoding="utf-8")

    print_status(kb)

    rows = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert ["sources", "1"] in rows


def test_settings_file_without_key_value_pairs_is_reported(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "GLOBAL_CONFIG_PATH", tmp_path / "global.yaml")
    kb = _make_kb(tmp_path)
    path = kb / ".openkb" / "config.yaml"
    path.write_text("model:gpt-5.4-mini\n", encoding="utf-8")  # no space after ':'

    with caplog.at_level(logging.WARNING, logger="openkb.config"):
        loaded = config.load_config(path)
        effective, _ = config.resolve_effective_config(kb)

    assert loaded["model"] == effective["model"] == config.DEFAULT_CONFIG["model"]
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1  # two reads, one message
    assert str(path) in messages[0] and "key: value" in messages[0]


def test_import_reads_no_env_file_above_the_package(tmp_path):
    # A virtual environment inside a project: the project's .env is above the package.
    site = tmp_path / "project" / "venv"
    site.mkdir(parents=True)
    (site / "openkb").symlink_to(Path(openkb.__file__).parent, target_is_directory=True)
    (tmp_path / "project" / ".env").write_text("OPENKB_PROBE_672=1\n", encoding="utf-8")
    # A script file: with ``python -c`` python-dotenv searches the current folder.
    script = tmp_path / "probe.py"
    script.write_text(
        "import os, openkb.cli\n"
        "print(openkb.cli.__file__)\n"
        "print(os.environ.get('OPENKB_PROBE_672'))\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "OPENKB_PROBE_672"}
    env.update(HOME=str(tmp_path), PYTHONPATH=str(site))

    out = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert out == [str(site / "openkb" / "cli.py"), "None"]


def test_server_start_reads_the_token_of_its_folder(tmp_path, monkeypatch):
    import uvicorn

    from openkb import api

    (tmp_path / ".env").write_text("OPENKB_API_TOKEN=secret\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "environ", {**os.environ})
    os.environ.pop("OPENKB_API_TOKEN", None)
    monkeypatch.setattr(sys, "argv", ["openkb-web", "--host", "0.0.0.0"])
    started = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: started.append(kw["host"]))

    api.main()

    assert started == ["0.0.0.0"]


def test_kb_list_takes_the_time_of_the_last_compile_like_the_status_page(tmp_path):
    kb = _make_kb(tmp_path)
    for name, mtime in (("summaries", 1_000_000), ("concepts", 2_000_000)):
        (kb / "wiki" / name).mkdir()
        page = kb / "wiki" / name / "a.md"
        page.write_text("x", encoding="utf-8")
        os.utime(page, (mtime, mtime))

    listed = _kb_list_item(kb, "kb")["last_compile"]

    assert listed == get_kb_status(kb)["last_compile"][:19]

    (kb / "wiki" / "entities").mkdir()
    page = kb / "wiki" / "entities" / "b.md"
    page.write_text("x", encoding="utf-8")
    os.utime(page, (3_000_000, 3_000_000))
    assert _kb_list_item(kb, "kb")["last_compile"] == get_kb_status(kb)["last_compile"][:19]
