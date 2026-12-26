"""The search finds Russian, Ukrainian and mixed words however they are spelled (#560)."""

import sqlite3
import unicodedata

import pytest

from openkb.fts import fts_db_path, search

STRESS = "\u0301"
SOFT_HYPHEN = "\u00ad"


def _kb(tmp_path, text):
    pages = tmp_path / "wiki" / "summaries"
    pages.mkdir(parents=True)
    (pages / "a.md").write_text("filler " * 100 + text, encoding="utf-8")
    return tmp_path


def _apart(text):
    """Letters and their marks as two characters, as many PDF files store them."""
    return unicodedata.normalize("NFD", text)


@pytest.mark.parametrize(
    ("text", "query", "shown"),
    [
        ("Объём диска", "объем", "Объём"),
        ("Объем диска", "объём", "Объем"),
        ("ЁМКОСТЬ батареи", "емкость", "ЁМКОСТЬ"),
        ("Новий комп\u02bcютер", "комп'ютер", "комп\u02bcютер"),
        ("Новий комп'ютер", "комп\u02bcютер", "комп'ютер"),
        ("Новий комп\u2019ютер", "КОМП\u02bcЮТЕР", "комп\u2019ютер"),
        ("Список комп'ютерів", "комп\u2019ютер", "комп'ютерів"),
        (_apart("Нова їжа"), "їжа", "їжа"),
        ("Новый районный центр", _apart("районный"), "районный"),
        (f"Большой за{STRESS}мок", "замок", f"за{STRESS}мок"),
        ("Большой замок", f"за{STRESS}мок", "замок"),
        (f"Новый сер{SOFT_HYPHEN}вер", "сервер", "сервер"),
        ("Новые VPN-серверы", "VPN-сервер", "VPN-серверы"),
        ("Новый VPN-сервер", "VPN-сервера", "VPN-сервер"),
        ("Нова IP-адреса", "IP-адреси", "IP-адреса"),
        ("Restart the VPN-server", "VPN-servers", "VPN-server"),
        ("ETA公司", "ETA公司", "ETA公司"),
        ("ETA公司", "公司", "ETA公司"),
        ("東京タワー", "東京タワー", "東京タワー"),
        ("サーバーを再起動してください", "再起動", "再起動"),
    ],
)
def test_word_is_found_and_shown_as_written(tmp_path, text, query, shown):
    (hit,) = search(_kb(tmp_path, text), query)
    assert shown in hit["snippet"]


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("Грати в мяч", "ґрати"),
        ("Синій кит", "кіт"),
        ("Мои книги", "мой"),
        ("Install gpt-40", "gpt-4"),
        ("Version v0.5.10", "v0.5.1"),
    ],
)
def test_different_words_and_versions_stay_different(tmp_path, text, query):
    assert search(_kb(tmp_path, text), query) == []


def test_latin_apostrophe_still_separates_words(tmp_path):
    kb_dir = _kb(tmp_path, "l'ordinateur of the user's friend")
    assert search(kb_dir, "ordinateur")
    assert search(kb_dir, "user\u2019s")


def test_index_of_an_older_version_is_rebuilt_once(tmp_path):
    kb_dir = _kb(tmp_path, "Объём диска")
    page = (kb_dir / "wiki" / "summaries" / "a.md").stat()
    db_path = fts_db_path(kb_dir)
    db_path.parent.mkdir()
    # The index as the code before #560 left it: no version, the text as it was.
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE VIRTUAL TABLE fts USING fts5(content, raw UNINDEXED, kind UNINDEXED,"
        " path UNINDEXED, page UNINDEXED, tokenize='unicode61')"
    )
    con.execute("CREATE TABLE files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER)")
    con.execute(
        "INSERT INTO fts (content, raw, kind, path, page) VALUES (?, ?, ?, ?, ?)",
        ("Объём диска", "Объём диска", "summary", "summaries/a.md", None),
    )
    con.execute(
        "INSERT INTO files VALUES (?, ?, ?)", ("summaries/a.md", page.st_mtime, page.st_size)
    )
    con.commit()
    con.close()

    assert len(search(kb_dir, "объем")) == 1

    # A second search keeps the new index: a mark left in it is still there.
    con = sqlite3.connect(db_path)
    con.execute("UPDATE fts SET raw = 'kept'")
    con.commit()
    con.close()
    assert [hit["snippet"] for hit in search(kb_dir, "объем")] == ["kept"]
