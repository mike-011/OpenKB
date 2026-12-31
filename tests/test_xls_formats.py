"""What a reader for ``.xls`` files must keep; run these before changing it (#948).

``python-calamine``, which pandas names as the replacement for ``xlrd``, was
compared on 29 December 2026: versions 0.11.0 and 0.12.0 fail the Excel 95 test
and the formula test here, without any error. docs/dependency-pins.md has the
details.

No library here can write ``.xls``, so the files are made by hand, in the
container that Excel itself uses.
"""

from __future__ import annotations

import struct
from pathlib import Path

from openkb.excel import excel_to_markdown

SECTOR = 512
GENERAL, DATE, DATE_TIME, TIME = range(4)  # places in the list of cell formats
FORMATS = {164: "yyyy-mm-dd", 165: "yyyy-mm-dd hh:mm:ss", 166: "hh:mm:ss"}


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

    def text(self, row: int, column: int, value: str) -> bytes:
        return _record(0x204, struct.pack("<HHH", row, column, 0) + self._text(value, "<H"))

    @staticmethod
    def number(row: int, column: int, value: float, look: int = GENERAL) -> bytes:
        return _record(0x203, struct.pack("<HHHd", row, column, look, value))

    @staticmethod
    def boolean(row: int, column: int, value: bool) -> bytes:
        return _record(0x205, struct.pack("<HHHBB", row, column, GENERAL, value, 0))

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


def test_values_keep_their_look(tmp_path):
    book = _Book()
    book.add(
        "Дані",
        *(book.text(0, i, t) for i, t in enumerate(("місто", "NA", "007", "a|b"))),
        book.number(1, 0, 46024, DATE),
        book.number(1, 1, 46024.127777777778, DATE_TIME),
        book.number(1, 2, 0.5, TIME),
        book.boolean(1, 3, True),
        book.number(2, 0, 5),
        book.number(2, 1, 0),
        book.number(2, 2, 0.25),
        book.boolean(2, 3, False),
    )
    assert excel_to_markdown(book.save(tmp_path / "t.xls")) == (
        "## Дані\n\n"
        "| місто | NA | 007 | a\\|b |\n"
        "| --- | --- | --- | --- |\n"
        "| 2026-01-02 | 2026-01-02 03:04:00 | 12:00:00 | True |\n"
        "| 5 | 0 | 0.25 | False |\n"
    )


def test_all_sheets_are_kept(tmp_path):
    """Empty and hidden ones too; the text of merged cells is there once."""
    book = _Book()
    merged = _record(0xE5, struct.pack("<HHHHH", 1, 0, 0, 0, 1))
    book.add("First", book.text(0, 0, "title"), book.text(1, 1, "x"), merged)
    book.add("Empty")
    book.add("Hidden", book.text(2, 2, "Luna"), hidden=1)
    assert excel_to_markdown(book.save(tmp_path / "t.xls")) == (
        "## First\n\n| title |  |\n| --- | --- |\n|  | x |\n\n"
        "## Empty\n\n"
        "## Hidden\n\n| Luna |\n| --- |\n"
    )


def test_a_number_of_excel_95_does_not_become_a_date(tmp_path):
    book = _Book(excel95=True)
    book.add(
        "Лист1",
        book.text(0, 0, "ціна"),
        book.number(1, 0, 45000),
        book.number(2, 0, 45000, DATE),
    )
    assert excel_to_markdown(book.save(tmp_path / "t.xls")) == (
        "## Лист1\n\n| ціна |\n| --- |\n| 45000 |\n| 2023-03-15 |\n"
    )


def test_results_of_formulas_are_not_lost(tmp_path):
    """Some programs write the record number 0x0406 for a formula, Excel writes 6."""

    def formula(kind: int, row: int, result: float) -> bytes:
        code = b"\x1e\x01\x00"  # the formula itself: =1
        cell = struct.pack("<HHHdHIH", row, 0, GENERAL, result, 0, 0, len(code))
        return _record(kind, cell + code)

    book = _Book()
    book.add("Sum", book.text(0, 0, "sum"), formula(0x0006, 1, 2.5), formula(0x0406, 2, 7))
    assert excel_to_markdown(book.save(tmp_path / "t.xls")) == (
        "## Sum\n\n| sum |\n| --- |\n| 2.5 |\n| 7 |\n"
    )
