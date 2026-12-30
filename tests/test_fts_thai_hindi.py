"""Search for Thai words and for Hindi and other words with vowel signs (#701)."""

from __future__ import annotations

import sqlite3

import pytest

from openkb import fts

# No spaces between the words: "I use a new program. It is very good. The horse
# comes."
THAI = "ผมใช้โปรแกรมใหม่ ดีมาก ม้ามาที่นี่แล้วใช้Pythonเขียน"
PAGES = {
    "thai": THAI,
    "hindi": "हिन्दी भाषा में काम करते हैं। भाषाओं की सूची।",
    "letters": "ह न द भ ष",  # the letters of the Hindi words without their signs
    "tamil": "தமிழ் மொழி",
    "bengali": "বাংলা ভাষা",
    "joiner": "पक्\u200dष",
}


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    kb_dir = tmp_path_factory.mktemp("kb")
    folder = kb_dir / "wiki" / "summaries"
    folder.mkdir(parents=True)
    for name, text in PAGES.items():
        (folder / f"{name}.md").write_text(text, encoding="utf-8")
    return kb_dir


def _found(kb_dir, query):
    return sorted(hit["path"][10:-3] for hit in fts.search(kb_dir, query))


@pytest.mark.parametrize(
    "word",
    [
        "ผม",  # at the start of the sentence
        "โปรแกรม",  # in the middle
        "ใช้",
        "ใหม่",  # at the end of a run
        "มาก",
        "ม้า",  # with a tone mark
        "ดี",  # one letter with a mark
        "ก",  # one letter, also at the end of a run
        "ที่นี่",
        "Python",
        "ใช้Python",
        "Pythonเขียน",
        "เขียน",
    ],
)
def test_a_thai_word_inside_a_sentence_is_found(kb, word):
    assert _found(kb, word) == ["thai"]


@pytest.mark.parametrize(
    ("query", "pages"),
    [
        ("हिन्दी", ["hindi"]),
        ("भाषा", ["hindi"]),  # also the longer form on the page
        ("काम", ["hindi"]),
        ("कम", []),  # another vowel sign is another word
        ("தமிழ்", ["tamil"]),
        ("বাংলা", ["bengali"]),
        ("पक्ष", ["joiner"]),
        ("पक्\u200cष", ["joiner"]),
        ("न", ["letters"]),
        # Another tone mark, or words that are on no page.
        ("ม๊า", []),
        ("โรงเรียน", []),
    ],
)
def test_a_word_with_vowel_signs_matches_only_itself(kb, query, pages):
    assert _found(kb, query) == pages


def test_the_excerpt_shows_the_word(kb):
    (hit,) = fts.search(kb, "โปรแกรม")

    assert "โปรแกรม" in hit["snippet"]


def test_an_index_of_the_old_form_is_built_again(tmp_path):
    folder = tmp_path / "wiki" / "summaries"
    folder.mkdir(parents=True)
    (folder / "thai.md").write_text(THAI, encoding="utf-8")
    db_path = fts.fts_db_path(tmp_path)
    db_path.parent.mkdir()
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE VIRTUAL TABLE fts USING fts5(content, raw UNINDEXED, kind UNINDEXED,"
        " path UNINDEXED, page UNINDEXED, tokenize='unicode61')"
    )
    con.execute("CREATE TABLE files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER)")
    stat = (folder / "thai.md").stat()
    con.execute(
        "INSERT INTO files VALUES ('summaries/thai.md', ?, ?)", (stat.st_mtime, stat.st_size)
    )
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()

    assert _found(tmp_path, "โปรแกรม") == ["thai"]


# What goes into the index and into the query for these languages is unchanged.
@pytest.mark.parametrize(
    ("text", "indexed", "query"),
    [
        ("The servers, v0.5.1", "The servers, v0.5.1", '"The"* AND "serve"* AND "v0 5 1"'),
        ("Ёлки и об’єкти", "Елки и обєкти", '"Елки"* AND "и"* AND "обєк"*'),
        ("за\u0301мок gpt-4", "замок gpt-4", '"замок"* AND "gpt 4"'),
        ("q\u0303 naïve ✔\ufe0f", "q\u0303 naïve ✔\ufe0f", '"q"* AND "naïve"*'),
        ("ETA公司 川普政府", "ETA 公司  川普 普政 政府", '"ETA 公司" AND "川普 普政 政府"'),
    ],
)
def test_other_languages_are_as_before(text, indexed, query):
    assert " ".join(fts._row_for("p", "summary", None, text)[0].split()) == " ".join(
        indexed.split()
    )
    assert fts._fts_expr(text)[0] == query


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("เอกสารภาษาไทย และ/หรือ ภาษาอังกฤษ", "และ/หรือ"),
        ("กทม.แถลงข่าววันนี้", "กทม.แถลง"),
        ("โปรแกรม(ใหม่)ดี", "โปรแกรม(ใหม่)"),
        ("ไทย-จีน ความร่วมมือ", "ไทย-จีน"),
        ("ปี2567มีฝน", "2567มี"),
        ("ปี2567มีฝน", "ปี2567มี"),
        ("รุ่น ก/ข-ค ใหม่", "ก/ข-ค"),
    ],
)
def test_thai_words_with_a_sign_or_a_number_between_them(tmp_path, text, query):
    folder = tmp_path / "wiki" / "summaries"
    folder.mkdir(parents=True)
    (folder / "page.md").write_text(text, encoding="utf-8")
    assert _found(tmp_path, query) == ["page"]
