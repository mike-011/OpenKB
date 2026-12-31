"""Excel sheets as Markdown tables, without their empty rows and columns.

MarkItDown writes every row down to the last used cell. One forgotten cell in
the last row of a 4 KB file is then enough to fill the memory (#588).
"""

from __future__ import annotations

import datetime
import logging
import math
from collections.abc import Generator, Iterable, Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any

from openkb.add_failure import note_warning

EXCEL_EXTENSIONS = (".xlsx", ".xls")

logger = logging.getLogger(__name__)

# The cell types and error codes of xlrd, which pandas uses to read .xls files.
_XLS_NUMBER, _XLS_DATE, _XLS_ERROR = 2, 3, 5
# xlrd marks duration cells with this type in our second reading; its own types are 0 to 6.
_XLS_DURATION = 7
_XLS_ERRORS = {
    0x00: "#NULL!",
    0x07: "#DIV/0!",
    0x0F: "#VALUE!",
    0x17: "#REF!",
    0x1D: "#NAME?",
    0x24: "#NUM!",
    0x2A: "#N/A",
}


def _xlsx_sheets(path: Path) -> Generator[tuple[str, Iterable[Iterable[object]]]]:
    import openpyxl

    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            sheet.reset_dimensions()  # the size written in the file can be wrong
            yield sheet.title, sheet.iter_rows(values_only=True)
    finally:
        book.close()


def _xls_rows(frame: Any, sheet: Any, duration_sheet: Any) -> Iterator[Iterable[object]]:
    for r, row in enumerate(frame.itertuples(index=False, name=None)):
        values = list(row)
        if r < sheet.nrows:
            for c, kind in enumerate(sheet.row_types(r)):
                if kind == _XLS_ERROR and c < len(values):
                    code = sheet.cell_value(r, c)
                    values[c] = _XLS_ERRORS.get(code, values[c])
        if duration_sheet is not None and r < duration_sheet.nrows:
            for c, kind in enumerate(duration_sheet.row_types(r)):
                if kind == _XLS_DURATION and c < len(values):
                    raw = duration_sheet.cell_value(r, c)
                    if math.isfinite(raw):
                        try:
                            values[c] = datetime.timedelta(milliseconds=round(raw * 86_400_000))
                        except OverflowError:
                            pass
        yield values


def _xls_sheets(path: Path) -> Generator[tuple[str, Iterable[Iterable[object]]]]:
    # pandas 3.1 deprecates this engine. The console hides that warning (``cli.py``);
    # ``tests/test_xls_reader.py`` fails when the engine is gone (#947). calamine, the
    # replacement that pandas names, reads some files wrong without an error, so it is
    # not used (#948, docs/dependency-pins.md).
    import pandas as pd
    from openpyxl.styles.numbers import is_date_format, is_timedelta_format

    with ExitStack() as stack:
        excel = stack.enter_context(pd.ExcelFile(path, engine="xlrd"))
        sheets = pd.read_excel(
            excel, sheet_name=None, header=None, dtype=object, keep_default_na=False
        )
        book = excel.book
        duration_formats = [
            i
            for i, xf in enumerate(book.xf_list)
            if (fmt := book.format_map.get(xf.format_key)) is not None
            and is_date_format(fmt.format_str)
            and is_timedelta_format(fmt.format_str)
        ]
        durations = None
        if duration_formats and book.biff_version >= 50:
            # pandas loses the number format of a cell. xlrd's formatting_info also
            # loads every formatted blank cell, which can fill the memory (#588).
            # Read again without those cells and let xlrd mark the durations instead.
            second = stack.enter_context(
                pd.ExcelFile(
                    path,
                    engine="xlrd",
                    engine_kwargs={"on_demand": True, "ragged_rows": True},
                )
            )
            durations = second.book
            mapping = durations._xf_index_to_xl_type_map
            for i in duration_formats:
                if mapping.get(i) in (_XLS_NUMBER, _XLS_DATE):
                    mapping[i] = _XLS_DURATION

        for name, frame in sheets.items():
            sheet = book.sheet_by_name(name)
            duration_sheet = durations.sheet_by_name(name) if durations is not None else None
            yield str(name), _xls_rows(frame, sheet, duration_sheet)


def _cell(value: object) -> str:
    if isinstance(value, datetime.timedelta):
        micros = value // datetime.timedelta(microseconds=1)
        sign = "-" if micros < 0 else ""
        seconds, fraction = divmod(abs(micros), 1_000_000)
        minutes, second = divmod(seconds, 60)
        hour, minute = divmod(minutes, 60)
        duration = f"{sign}{hour:02d}:{minute:02d}:{second:02d}"
        if fraction:
            duration += f".{fraction:06d}".rstrip("0")
        return duration
    if isinstance(value, datetime.datetime) and value.time() == datetime.time():
        value = value.date()
    text = " ".join(str(value).split())
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _table(rows: Iterable[Iterable[object]]) -> str:
    # Only cells with content are kept, so gaps cost no memory.
    filled = []
    for row in rows:
        cells = {i: _cell(v) for i, v in enumerate(row) if v is not None and v == v}
        cells = {i: text for i, text in cells.items() if text}
        if cells:
            filled.append(cells)
    columns = sorted(set().union(*filled))
    lines = ["| " + " | ".join(cells.get(i, "") for i in columns) + " |" for cells in filled]
    lines[1:1] = ["| " + " | ".join("---" for _ in columns) + " |"] if lines else []
    return "\n".join(lines)


def excel_to_markdown(path: Path) -> str | None:
    """Each sheet as a heading and a table; its first row with content is the header.

    ``None`` when the file cannot be read this way, for example a web page that
    was saved as ``.xls``. MarkItDown knows some of these cases. For an ``.xls``
    file a warning says so, on the console, in the log of the server and with the
    result of an add: its reader can also be missing (#947). MarkItDown reads real
    ``.xls`` files with the same engine, so then the add fails (#958).
    """
    sheets = _xlsx_sheets(path) if path.suffix.lower() == ".xlsx" else _xls_sheets(path)
    try:
        with closing(sheets):
            parts = [f"## {name}\n\n{_table(rows)}".strip() for name, rows in sheets]
    except Exception as exc:  # the readers raise many types for a file they do not know
        if path.suffix.lower() == ".xls":
            cause = " ".join(str(exc).split())[:200].rstrip(".") or type(exc).__name__
            logger.warning(
                "%s: the reader for .xls files could not be used (%s). MarkItDown tries to "
                "read the file instead. If it can, check the result: empty rows and columns "
                "are kept, and dates and numbers can look different.",
                path.name,
                cause,
            )
            note_warning("xls_other_reader")  # for the web interface
        logger.info("Not read as Excel, left to MarkItDown: %s", path.name, exc_info=True)
        return None
    return "\n\n".join(parts) + "\n"
