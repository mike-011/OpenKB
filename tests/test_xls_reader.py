"""The reader for old Excel files (``.xls``) must not stop working in silence (#947).

pandas 3.1 deprecates its ``xlrd`` engine. Without it every ``.xls`` file would go
to MarkItDown, and nobody would know. These tests need no Excel: the file is an
Excel 2 file made by hand.
"""

from __future__ import annotations

import logging
import struct
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb.agent.compiler import CompileOutcome
from openkb.cli import cli
from openkb.excel import excel_to_markdown

TABLE = "| name | city |\n| --- | --- |\n| Luna | Kyiv |\n"
WARNING = "the reader for .xls files could not be used"


def _xls(path: Path) -> Path:
    def record(kind: int, data: bytes) -> bytes:
        return struct.pack("<HH", kind, len(data)) + data

    cells = {(0, 0): b"name", (0, 1): b"city", (1, 0): b"Luna", (1, 1): b"Kyiv"}
    texts = [
        record(0x04, struct.pack("<HH3xB", *place, len(text)) + text)
        for place, text in cells.items()
    ]
    path.write_bytes(
        record(0x09, struct.pack("<HH", 2, 0x10)) + b"".join(texts) + record(0x0A, b"")
    )
    return path


def _without_the_engine(monkeypatch) -> None:
    """pandas as it will be when the engine is removed."""
    from pandas.io.excel._base import ExcelFile

    engines = {name: reader for name, reader in ExcelFile._engines.items() if name != "xlrd"}
    monkeypatch.setattr(ExcelFile, "_engines", engines)


def test_pandas_still_has_the_engine(tmp_path, caplog):
    """When this fails after an update of pandas, no real ``.xls`` file can be added.

    Do not update before another reader passes ``tests/test_xls_formats.py`` (#948).
    """
    table = excel_to_markdown(_xls(tmp_path / "old.xls"))
    assert table is not None and table.endswith(TABLE), caplog.text
    assert WARNING not in caplog.text


def test_a_missing_engine_is_named(tmp_path, monkeypatch, caplog):
    _without_the_engine(monkeypatch)
    assert excel_to_markdown(_xls(tmp_path / "old.xls")) is None
    (record,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    text = record.getMessage()
    assert text.startswith("old.xls: ") and WARNING in text
    assert "xlrd" in text and "MarkItDown tries to read the file instead" in text


def test_a_web_page_saved_as_xls_is_named(tmp_path, caplog):
    path = tmp_path / "page.xls"
    path.write_text("<html><table><tr><td>x</td></tr></table></html>", encoding="utf-8")
    assert excel_to_markdown(path) is None
    (record,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert record.getMessage().startswith("page.xls: ") and "\n" not in record.getMessage()


@pytest.fixture
def _no_model(monkeypatch):
    async def compile_short_doc(*args, **kwargs):
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)


@pytest.mark.parametrize("readable", [True, False])
def test_the_user_of_openkb_add_is_told(kb_dir, tmp_path, caplog, _no_model, readable):
    path = tmp_path / "old.xls"
    if readable:
        _xls(path)
    else:
        path.write_text("<html><body><p>Luna</p></body></html>", encoding="utf-8")
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", str(path)])
    assert result.exit_code == 0, result.output
    assert (WARNING in caplog.text) is not readable
