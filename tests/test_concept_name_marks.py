"""Concept, entity and chat names keep vowel signs and joiners (#642, #643).

English, Russian and Ukrainian names must be the same as before. A knowledge
base that already has a page under the old file name must keep using it.
"""

from __future__ import annotations

import asyncio
import json

import pytest

import openkb.agent.compiler as compiler
from openkb.agent import page_names
from openkb.agent.chat import _save_transcript
from openkb.agent.chat_session import ChatSession
from openkb.agent.page_names import keep_pages_without_marks, with_digest
from openkb.converter import _sanitize_stem

HINDI = "हिन्दी भाषा"
HINDI_PAGE = "हिन्दी-भाषा"
HINDI_OLD_PAGE = "ह-न-द--भ-ष"  # what the code before the fix made of HINDI
ZWNJ, ZWJ = "\u200c", "\u200d"
PERSIAN = f"می{ZWNJ}شود"
SINHALA = f"ශ්{ZWJ}රී"


# name, concept and entity page, document, saved chat
@pytest.mark.parametrize(
    ("name", "page", "document", "chat"),
    [
        ("Neural Networks", "Neural-Networks", "Neural-Networks", "neural-networks"),
        ("Gödel's café, naïve", "Gödel-s-café--naïve", "Gödel-s-café-naïve", "gödel-s-café-naïve"),
        ("Go\u0308del", "Gödel", "Gödel", "go-del"),
        ("Объём ёлки: йод", "Объём-ёлки--йод", "Объём-ёлки-йод", "объём-ёлки-йод"),
        ("Їжак, ґанок, є", "Їжак--ґанок--є", "Їжак-ґанок-є", "їжак-ґанок-є"),
        ("об'єкт", "об-єкт", "об-єкт", "об-єкт"),
        ("об’єкт", "об-єкт", "об-єкт", "об-єкт"),
        ("обʼєкт", "обʼєкт", "обʼєкт", "обʼєкт"),
        ("за\u0301мок", "за-мок", "за\u0301мок", "за-мок"),
        ("q\u0303 sign", "q--sign", "q\u0303-sign", "q-sign"),
        ("GPT-4 та ШІ_2 (2024)", "GPT-4-та-ШІ_2--2024", "GPT-4-та-ШІ_2-2024", "gpt-4-та-ші-2-2024"),
        ("1\ufe0f\u20e3 крок ✔\ufe0f", "1---крок", "1\ufe0f-крок", "1-крок"),
        (f"Auf{ZWNJ}lage", "Auf-lage", f"Auf{ZWNJ}lage", "auf-lage"),
        (f"а{ZWJ}б 👨{ZWJ}👩", "а-б", f"а{ZWJ}б", "а-б"),
    ],
)
def test_english_russian_and_ukrainian_names_are_as_before(tmp_path, name, page, document, chat):
    assert compiler._sanitize_concept_name(name) == page
    assert _sanitize_stem(name) == document
    if "\u0308" not in name:  # a saved chat name is not normalized first
        assert _chat_slug(tmp_path, name) == chat


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (HINDI, HINDI_PAGE),
        ("தமிழ் மொழி", "தமிழ்-மொழி"),
        ("বাংলা ভাষা", "বাংলা-ভাষা"),
        ("ภาษาไทย ที่นี่", "ภาษาไทย-ที่นี่"),
        ("مُحَمَّد", "مُحَمَّد"),
        (PERSIAN, PERSIAN),
        (SINHALA, SINHALA),
        # A joiner that is not between two letters goes, without a hyphen.
        (f"{HINDI}{ZWJ}", HINDI_PAGE),
        (f"می{ZWNJ} شود", "می-شود"),
    ],
)
def test_names_keep_their_marks_and_joiners(tmp_path, name, expected):
    assert compiler._sanitize_concept_name(name) == expected
    assert _chat_slug(tmp_path, name) == expected.lower()


def test_a_long_name_is_not_cut_after_a_joiner():
    # The name is cut at 229 bytes, directly after the joiner, for the digest.
    start = "aaaa" + "می" * 55 + "ی"
    assert len((start + ZWNJ).encode("utf-8")) == 229

    cleaned = compiler._sanitize_concept_name(start + ZWNJ + "شود" * 20)

    assert len(cleaned.encode("utf-8")) <= 238
    assert cleaned.rpartition("-")[0] == start


def _chat_slug(kb_dir, title):
    session = ChatSession.new(kb_dir, "fake/m", "en")
    session.title = title
    session.user_turns, session.assistant_texts = ["question"], ["answer"]
    session.created_at = "2026-01-02T00:00:00"
    path = _save_transcript(kb_dir, session, name=None)
    path.unlink()
    return path.stem.removesuffix("-20260102")


def _compile(kb_dir, monkeypatch, plan):
    """Compile one document with a model that answers with ``plan``."""
    source = kb_dir / "wiki" / "sources" / "doc.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("text", encoding="utf-8")
    (kb_dir / ".openkb").mkdir(exist_ok=True)
    (kb_dir / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    page = json.dumps({"description": "d", "content": "New text", "type": "other"})

    def sync_call(model, messages, step, *args, **kwargs):
        return json.dumps(plan) if step == "concepts-plan" else page

    async def async_call(model, messages, step, *args, **kwargs):
        return page

    monkeypatch.setattr(compiler, "_max_input_tokens", lambda model: None)
    monkeypatch.setattr(compiler, "_llm_call", sync_call)
    monkeypatch.setattr(compiler, "_llm_call_async", async_call)
    outcome = asyncio.run(compiler.compile_short_doc("doc", source, kb_dir, "fake/m"))
    assert outcome is not None and outcome.complete


def _old_page(kb_dir, folder, name=HINDI_OLD_PAGE):
    path = kb_dir / "wiki" / folder / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\nsources: ["summaries/first.md"]\n---\n\nOld text', encoding="utf-8")
    return path


def _pages(kb_dir, folder):
    return sorted(p.stem for p in (kb_dir / "wiki" / folder).glob("*.md"))


def _plan(action, name):
    item = name if action == "related" else {"name": name, "title": name, "type": "other"}
    group = {"create": [], "update": [], "related": [], action: [item]}
    empty = {"create": [], "update": [], "related": []}
    return {"concepts": group, "entities": empty}, {"concepts": empty, "entities": group}


@pytest.mark.parametrize("folder", ["concepts", "entities"])
@pytest.mark.parametrize("action", ["create", "update", "related"])
@pytest.mark.parametrize("name", [HINDI, HINDI_OLD_PAGE])
def test_a_page_under_the_old_name_is_used(tmp_path, monkeypatch, folder, action, name):
    old = _old_page(tmp_path, folder)
    concepts, entities = _plan(action, name)

    _compile(tmp_path, monkeypatch, concepts if folder == "concepts" else entities)

    assert _pages(tmp_path, folder) == [HINDI_OLD_PAGE]
    text = old.read_text(encoding="utf-8")
    assert "summaries/first" in text
    assert "summaries/doc" in text  # the new document is linked to the old page


@pytest.mark.parametrize("folder", ["concepts", "entities"])
def test_a_page_under_the_new_name_comes_first(tmp_path, monkeypatch, folder):
    old = _old_page(tmp_path, folder)
    before = old.read_text(encoding="utf-8")
    _old_page(tmp_path, folder, HINDI_PAGE)
    concepts, entities = _plan("update", HINDI)

    _compile(tmp_path, monkeypatch, concepts if folder == "concepts" else entities)

    assert _pages(tmp_path, folder) == sorted([HINDI_PAGE, HINDI_OLD_PAGE])
    assert old.read_text(encoding="utf-8") == before


def test_a_new_concept_gets_the_full_name(tmp_path, monkeypatch):
    _compile(tmp_path, monkeypatch, _plan("create", HINDI)[0])

    assert _pages(tmp_path, "concepts") == [HINDI_PAGE]


def test_a_readable_sign_name_does_not_fall_back_to_an_old_page(tmp_path, monkeypatch):
    # "C++" had the file C.md before #612. That is not a matter of vowel signs.
    _old_page(tmp_path, "concepts", "C")

    _compile(tmp_path, monkeypatch, _plan("create", "C++")[0])

    assert _pages(tmp_path, "concepts") == ["C", "Cpp"]


@pytest.mark.parametrize("name", ["हिन्दी" * 60, "می\u200cشود" * 40])
def test_a_very_long_name_with_marks_is_no_error(tmp_path, name):
    items, related = [{"name": name}], [name]

    keep_pages_without_marks(
        tmp_path, items, related, compiler._sanitize_concept_name, compiler._name_without_marks
    )

    assert items == [{"name": name}] and related == [name]


def _two(first, second):
    items = [{"name": n, "title": n, "type": "other"} for n in (first, second)]
    empty = {"create": [], "update": [], "related": []}
    return {"concepts": {**empty, "create": items}, "entities": empty}


HAIR, SPEECH = "बाल", "बोल"  # both had the file name "ब-ल"


@pytest.mark.parametrize("about", [None, HAIR, SPEECH])
def test_two_names_with_one_old_page_get_two_pages(tmp_path, monkeypatch, about):
    page = _old_page(tmp_path, "concepts", "ब-ल")
    if about:
        page.write_text(page.read_text(encoding="utf-8") + f"\n\n# {about}\n", encoding="utf-8")
    _compile(tmp_path, monkeypatch, _two(HAIR, SPEECH))
    other = HAIR if about == SPEECH else SPEECH
    assert _pages(tmp_path, "concepts") == sorted(["ब-ल", other])


def test_two_names_with_one_new_file_name_get_two_pages(tmp_path, monkeypatch):
    first, second = "बाल/विकास", "बाल विकास"
    old = _old_page(tmp_path, "concepts", compiler._name_without_marks(first))
    _compile(tmp_path, monkeypatch, _two(first, second))
    assert _pages(tmp_path, "concepts") == sorted([old.stem, "बाल-विकास"])

    text = with_digest(old.stem, second)
    (tmp_path / "wiki/concepts/बाल-विकास.md").rename(tmp_path / f"wiki/concepts/{text}.md")
    _compile(tmp_path, monkeypatch, _two(first, second))
    assert _pages(tmp_path, "concepts") == sorted([old.stem, text])


@pytest.mark.parametrize("headings", [False, True])
@pytest.mark.parametrize("names", [("बाल/विकास", "बाल विकास"), ("बाल?", "बाल"), ("बाल", "बाल?")])
def test_the_next_documents_find_the_same_two_pages(tmp_path, monkeypatch, names, headings):
    old = _old_page(tmp_path, "concepts", compiler._name_without_marks(names[0]))
    new = compiler._sanitize_concept_name(names[1])
    _compile(tmp_path, monkeypatch, _two(*names))
    pages = {name: tmp_path / f"wiki/concepts/{s}.md" for name, s in zip(names, (old.stem, new))}
    for name, page in pages.items():
        page.write_text(f"# {name}" if headings else "Text", encoding="utf-8")

    orders = [names, names[::-1]] if headings else [names, names]
    for order in orders:
        _compile(tmp_path, monkeypatch, _two(*order))
        assert _pages(tmp_path, "concepts") == sorted([old.stem, new])


def test_one_name_finds_its_old_page_next_to_the_new_page_of_another(tmp_path, monkeypatch):
    old = _old_page(tmp_path, "concepts", "ब-ल-व-क-स")
    old.write_text("# बाल/विकास", encoding="utf-8")
    other = _old_page(tmp_path, "concepts", "बाल-विकास")
    other.write_text("# बाल विकास", encoding="utf-8")
    plan = _two("बाल/विकास", "x")
    plan["concepts"]["create"].pop()
    _compile(tmp_path, monkeypatch, plan)
    assert "New text" in old.read_text(encoding="utf-8")
    assert other.read_text(encoding="utf-8") == "# बाल विकास"


def test_a_longer_word_in_the_heading_is_another_word():
    assert not page_names._is_about("# भारती", "भारत")
    assert page_names._is_about("# भारत और", "भारत")


def test_both_old_pages_of_two_names_are_updated(tmp_path, monkeypatch):
    second = with_digest("ब-ल", SPEECH)
    pages = [_old_page(tmp_path, "concepts", name) for name in ("ब-ल", second)]
    _compile(tmp_path, monkeypatch, _two(HAIR, SPEECH))
    assert _pages(tmp_path, "concepts") == sorted(["ब-ल", second])
    assert all("summaries/doc" in page.read_text(encoding="utf-8") for page in pages)


def test_a_name_with_a_joiner_and_one_with_a_space_get_two_pages(tmp_path, monkeypatch):
    _old_page(tmp_path, "concepts", "می-شود")
    _compile(tmp_path, monkeypatch, _two(PERSIAN, "می شود"))
    assert _pages(tmp_path, "concepts") == sorted(["می-شود", PERSIAN])


@pytest.mark.parametrize("name", [f"{HINDI} C++", "हिन्दी " * 30])
def test_an_old_page_with_a_sign_or_a_digest_is_used(tmp_path, monkeypatch, name):
    old = _old_page(tmp_path, "concepts", compiler._name_without_marks(name))
    _compile(tmp_path, monkeypatch, _plan("create", name)[0])
    assert _pages(tmp_path, "concepts") == [old.stem]
