"""Excel and CSV files with many empty rows (#588)."""

from __future__ import annotations

import datetime
import struct
import zipfile

import openpyxl
import pytest

from openkb.converter import convert_document
from openkb.excel import excel_to_markdown


def _markdown(path, kb_dir) -> str:
    return convert_document(path, kb_dir).source_path.read_text(encoding="utf-8")


def _workbook(path, cells):
    book = openpyxl.Workbook()
    for ref, value in cells.items():
        book.active[ref] = value
    book.save(path)
    return path


def test_a_cell_in_the_last_corner_adds_one_row(kb_dir):
    cells = {"A1": "name", "C1": "a|b", "A3": "x", "C3": 5, "XFD1048576": 0.123456789}
    path = _workbook(kb_dir / "raw" / "t.xlsx", cells)
    assert _markdown(path, kb_dir) == (
        "## Sheet\n\n"
        "| name | a\\|b |  |\n"
        "| --- | --- | --- |\n"
        "| x | 5 |  |\n"
        "|  |  | 0.123456789 |\n"
    )


def test_values_keep_their_look(tmp_path):
    cells = {
        "A1": datetime.datetime(2026, 1, 2),
        "B1": datetime.datetime(2026, 1, 2, 3, 4),
        "C1": "two\nlines",
        "D1": True,
        "E1": "NA",
        "F1": 0,
    }
    table = excel_to_markdown(_workbook(tmp_path / "t.xlsx", cells))
    assert "| 2026-01-02 | 2026-01-02 03:04:00 | two lines | True | NA | 0 |" in table


def test_all_sheets_are_kept(tmp_path):
    book = openpyxl.Workbook()
    book.active["A1"] = "first"
    book.create_sheet("Empty")
    book.create_sheet("Дані")["B2"] = "друга"
    book.save(tmp_path / "t.xlsx")
    assert excel_to_markdown(tmp_path / "t.xlsx") == (
        "## Sheet\n\n| first |\n| --- |\n\n## Empty\n\n## Дані\n\n| друга |\n| --- |\n"
    )


def test_old_excel_files(tmp_path):
    """No library here can write .xls, so this is an Excel 2 file made by hand."""

    def record(kind: int, data: bytes) -> bytes:
        return struct.pack("<HH", kind, len(data)) + data

    def text(row: int, column: int, value: bytes) -> bytes:
        cell = struct.pack("<HH3xB", row, column, len(value))
        return record(0x04, cell + value)

    number = record(0x03, struct.pack("<HH3xd", 16383, 2, 2.5))
    path = tmp_path / "t.xls"
    path.write_bytes(
        record(0x09, struct.pack("<HH", 2, 0x10))
        + text(0, 0, b"name")
        + text(0, 2, b"NA")
        + text(16383, 0, b"last")
        + number
        + record(0x0A, b"")
    )
    table = excel_to_markdown(path)
    assert table.endswith("| name | NA |\n| --- | --- |\n| last | 2.5 |\n")


def test_a_file_that_openpyxl_refuses_goes_to_markitdown(kb_dir, tmp_path):
    """Some programs write the attribute showZeroes, which MarkItDown repairs."""
    good = _workbook(tmp_path / "good.xlsx", {"A1": "name", "A2": "x"})
    path = kb_dir / "raw" / "t.xlsx"
    with zipfile.ZipFile(good) as source, zipfile.ZipFile(path, "w") as target:
        for item in source.infolist():
            data = source.read(item).replace(b"<sheetView ", b'<sheetView showZeroes="1" ')
            target.writestr(item, data)
    assert excel_to_markdown(path) is None
    assert "| x |" in _markdown(path, kb_dir)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_empty_rows_of_a_csv_file(kb_dir, ending):
    path = kb_dir / "raw" / "t.csv"
    path.write_bytes(ending.join(["name,b", "x,", ",", ",", "y,2", ",", ""]).encode())
    assert _markdown(path, kb_dir).strip() == "| name | b |\n| --- | --- |\n| x |  |\n| y | 2 |"
