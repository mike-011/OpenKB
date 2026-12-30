"""Excel and CSV files with many empty rows (#588)."""

from __future__ import annotations

import datetime
import struct
import zipfile
from pathlib import Path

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


# No library here can write .xls, so these tests build a workbook of Excel 97.
SECTOR = 512
GENERAL, DATE, TIME, HOURS, MINUTES = 0, 1, 3, 4, 5  # places in the cell format list
FORMATS = {
    164: "yyyy-mm-dd",
    165: "yyyy-mm-dd hh:mm:ss",
    166: "hh:mm:ss",
    167: "[h]:mm:ss",
    168: "[mm]:ss",
}


def _record(kind: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", kind, len(data)) + data


def _container(stream: bytes, name: str) -> bytes:
    """An OLE2 file with one stream: sector 0 is the FAT, 1 the folder, then the data."""
    stream = stream.ljust(4096, b"\0")  # a shorter one would need a second kind of FAT
    count = -(-len(stream) // SECTOR)
    end, free, fat = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    chain = [fat, end, *range(3, count + 2), end]
    assert len(chain) <= SECTOR // 4, "too long for one FAT sector"

    def entry(title: str, kind: int, child: int, start: int, size: int) -> bytes:
        text = title.encode("utf-16-le") + b"\0\0"
        head = text.ljust(64, b"\0") + struct.pack("<HBB", len(text), kind, 1)
        return head + struct.pack("<III36xIII", free, free, child, start, size, 0)

    header = bytes.fromhex("d0cf11e0a1b11ae1") + bytes(16)
    header += struct.pack("<HHHHH6x", 0x3E, 3, 0xFFFE, 9, 6)
    header += struct.pack("<IIIIIIIII", 0, 1, 1, 0, 4096, end, 0, end, 0)
    header += struct.pack("<109I", 0, *[free] * 108)
    folder = entry("Root Entry", 5, 1, end, 0) + entry(name, 2, free, 2, len(stream))
    return (
        header
        + struct.pack("<128I", *chain, *[free] * (128 - len(chain)))
        + folder.ljust(SECTOR, b"\0")
        + stream.ljust(count * SECTOR, b"\0")
    )


class _Book:
    """The few records that a workbook of Excel 97 (or Excel 95) needs."""

    def __init__(self, *, excel95: bool = False) -> None:
        self.excel95 = excel95
        self.sheets: list[tuple[str, int, bytes]] = []

    def _text(self, text: str, size: str) -> bytes:
        if self.excel95:
            data = text.encode("cp1251")
            return struct.pack(size, len(data)) + data
        return struct.pack(size, len(text)) + b"\1" + text.encode("utf-16-le")

    def _start(self, kind: int) -> bytes:
        version = 0x0500 if self.excel95 else 0x0600
        tail = b"" if self.excel95 else bytes(8)
        return _record(0x809, struct.pack("<HHHH", version, kind, 0, 1997) + tail)

    @staticmethod
    def number(row: int, column: int, value: float, look: int = GENERAL) -> bytes:
        return _record(0x203, struct.pack("<HHHd", row, column, look, value))

    def add(self, name: str, *cells: bytes, hidden: int = 0) -> None:
        self.sheets.append((name, hidden, b"".join(cells)))

    def save(self, path: Path) -> Path:
        head = self._start(5) + _record(0x42, struct.pack("<H", 1251 if self.excel95 else 1200))
        font = struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0)
        head += _record(0x31, font + self._text("Arial", "<B")) * 4
        # Excel writes the name of the plain format into the file as well.
        for number, look in {0: "General", **FORMATS}.items():
            size = "<B" if self.excel95 else "<H"
            head += _record(0x41E, struct.pack("<H", number) + self._text(look, size))
        for number in (0, *FORMATS):
            rest = bytes(10 if self.excel95 else 14)
            head += _record(0xE0, struct.pack("<HHH", 0, number, 1) + rest)

        def table(places: list[int]) -> bytes:
            return b"".join(
                _record(0x85, struct.pack("<IBB", place, hidden, 0) + self._text(name, "<B"))
                for place, (name, hidden, _) in zip(places, self.sheets)
            )

        end = _record(0x0A)
        bodies = [self._start(0x10) + cells + end for _, _, cells in self.sheets]
        place = len(head + table([0] * len(bodies)) + end)
        places = []
        for body in bodies:
            places.append(place)
            place += len(body)
        stream = head + table(places) + end + b"".join(bodies)
        path.write_bytes(_container(stream, "Book" if self.excel95 else "Workbook"))
        return path


def test_error_cells_keep_their_text(tmp_path):
    """An error is not an empty cell, and a formula that failed shows its error too."""

    def error(row, column, code):
        return _record(0x205, struct.pack("<HHHBB", row, column, GENERAL, code, 1))

    formula = b"\x1e\x01\x00"
    result = bytes([2, 0, 0x0F, 0, 0, 0, 255, 255])
    failed = _record(
        0x0006, struct.pack("<HHH", 1, 0, GENERAL) + result + struct.pack("<HIH", 0, 0, 3) + formula
    )
    book = _Book()
    book.add("First", error(1, 2, 0x07), error(1, 3, 0x2A))
    book.add("Empty")
    book.add("Second", failed)
    new = openpyxl.Workbook()
    new.active.title = "First"
    new.active["C2"] = "#DIV/0!"
    new.active["D2"] = "#N/A"
    new.create_sheet("Empty")
    new.create_sheet("Second")["A2"] = "#VALUE!"
    new.save(tmp_path / "t.xlsx")

    expected = (
        "## First\n\n| #DIV/0! | #N/A |\n| --- | --- |\n\n"
        "## Empty\n\n"
        "## Second\n\n| #VALUE! |\n| --- |\n"
    )
    assert excel_to_markdown(book.save(tmp_path / "t.xls")) == expected
    assert excel_to_markdown(tmp_path / "t.xlsx") == expected


@pytest.mark.parametrize("suffix", [".xls", ".xlsx"])
def test_durations_are_written_as_hours(tmp_path, suffix):
    """Only the number format makes a cell a duration; the same number can be a date."""
    path = tmp_path / ("t" + suffix)
    values = [1.25, 1.0, 0.5, 30.5 / 24]
    if suffix == ".xls":
        book = _Book()
        book.add(
            "Sheet",
            *(book.number(0, c, v, HOURS) for c, v in enumerate(values)),
            book.number(1, 0, 46024, DATE),
            book.number(1, 1, 0.5, TIME),
            book.number(1, 2, 1.25),
            book.number(1, 3, 1.25, MINUTES),
            # A formatted blank cell far away must not change the table.
            _record(0x201, struct.pack("<HHH", 100, 20, HOURS)),
        )
        book.save(path)
    else:
        new = openpyxl.Workbook()
        sheet = new.active
        for c, v in enumerate(values, 1):
            sheet.cell(1, c, datetime.timedelta(days=v)).number_format = "[h]:mm:ss"
        sheet["A2"] = datetime.datetime(2026, 1, 2)
        sheet["A2"].number_format = "yyyy-mm-dd"
        sheet["B2"] = datetime.time(12, 0)
        sheet["B2"].number_format = "hh:mm:ss"
        sheet["C2"] = 1.25
        sheet["D2"] = datetime.timedelta(days=1.25)
        sheet["D2"].number_format = "[mm]:ss"
        new.save(path)

    assert excel_to_markdown(path) == (
        "## Sheet\n\n"
        "| 30:00:00 | 24:00:00 | 12:00:00 | 30:30:00 |\n"
        "| --- | --- | --- | --- |\n"
        "| 2026-01-02 | 12:00:00 | 1.25 | 30:00:00 |\n"
    )


@pytest.mark.parametrize(
    "unit_format",
    ['0.00" [m]"', '0" [s]"', '0.0" [h]"'],
)
def test_a_unit_in_brackets_does_not_make_a_duration(tmp_path, monkeypatch, unit_format):
    """Quoted text is only a label of a plain number."""
    monkeypatch.setitem(FORMATS, 169, unit_format)
    unit = len(FORMATS)
    book = _Book()
    book.add("Sheet", book.number(0, 0, 12.5, unit), book.number(0, 1, 12.5, HOURS))
    new = openpyxl.Workbook()
    new.active["A1"] = 12.5
    new.active["A1"].number_format = unit_format
    new.active["B1"] = datetime.timedelta(days=12.5)
    new.active["B1"].number_format = "[h]:mm:ss"
    new.save(tmp_path / "t.xlsx")

    expected = "## Sheet\n\n| 12.5 | 300:00:00 |\n| --- | --- |\n"
    assert excel_to_markdown(book.save(tmp_path / "t.xls")) == expected
    assert excel_to_markdown(tmp_path / "t.xlsx") == expected
