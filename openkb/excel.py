"""Excel sheets as Markdown tables, without their empty rows and columns.

MarkItDown writes every row down to the last used cell. One forgotten cell in
the last row of a 4 KB file is then enough to fill the memory (#588).
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Iterable, Iterator
from pathlib import Path

from openkb.add_failure import note_warning

EXCEL_EXTENSIONS = (".xlsx", ".xls")

logger = logging.getLogger(__name__)


def _xlsx_sheets(path: Path) -> Iterator[tuple[str, Iterable[Iterable[object]]]]:
    import openpyxl

    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            sheet.reset_dimensions()  # the size written in the file can be wrong
            yield sheet.title, sheet.iter_rows(values_only=True)
    finally:
        book.close()


def _xls_sheets(path: Path) -> Iterator[tuple[str, Iterable[Iterable[object]]]]:
    # pandas 3.1 deprecates this engine. The console hides that warning (``cli.py``);
    # ``tests/test_xls_reader.py`` fails when the engine is gone (#947). calamine, the
    # replacement that pandas names, reads some files wrong without an error, so it is
    # not used (#948, docs/dependency-pins.md).
    import pandas as pd

    sheets = pd.read_excel(
        path, sheet_name=None, header=None, engine="xlrd", dtype=object, keep_default_na=False
    )
    for name, frame in sheets.items():
        yield str(name), frame.itertuples(index=False, name=None)


def _cell(value: object) -> str:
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
