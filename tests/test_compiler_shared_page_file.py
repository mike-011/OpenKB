"""Two concepts, or two entities, never end in one page file (#612)."""

from __future__ import annotations

import asyncio
import json
import unicodedata

import pytest

import openkb.agent.compiler as compiler
from openkb import frontmatter
from openkb.agent import page_names

RU = (
    "Соглашение о предоставлении услуг по сопровождению программного обеспечения и технической "
    "поддержке пользователей в городе "
)
UK = (
    "Угода про надання послуг із супроводу програмного забезпечення та технічної підтримки "
    "користувачів і їхніх представників у місті "
)
PAIRS = [
    (RU + "Киев", RU + "Львов"),
    (UK + "Київ", UK + "Львів"),
    ("Договор/оферта", "Договор&оферта"),
    ("x" * 236 + "/a", "x" * 236 + "&a"),
]


@pytest.fixture
def compile_doc(tmp_path, monkeypatch):
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    for name in ("sources", "summaries", "concepts", "entities"):
        (tmp_path / "wiki" / name).mkdir(parents=True)
    monkeypatch.setattr(compiler, "_max_input_tokens", lambda model: None)
    monkeypatch.setattr(compiler.retry_policy, "backoff_seconds", lambda attempt: 0)

    def run(kind: str, titles, doc: str = "doc"):
        source = tmp_path / "wiki" / "sources" / f"{doc}.md"
        source.write_text("text", encoding="utf-8")
        items = [{"name": t, "title": t, "type": "organization"} for t in titles]
        empty = {"create": [], "update": [], "related": []}
        plan = {"concepts": empty, "entities": empty, kind: {**empty, "create": items}}

        def sync_call(model, messages, step, *args, **kwargs):
            if step == "concepts-plan":
                return json.dumps(plan)
            return json.dumps({"description": "d", "content": "S"}) if step == "summary" else "S"

        async def async_call(model, messages, step, *args, **kwargs):
            prompt = messages[-1]["content"]
            title = next(t for t in sorted(titles, key=len, reverse=True) if t in prompt)
            old = " ".join(t for t in EVERY if f"Page of <{t}>" in prompt)
            return json.dumps(
                {"description": "d", "content": f"Page of <{title}>. Earlier text: {old}"}
            )

        monkeypatch.setattr(compiler, "_llm_call", sync_call)
        monkeypatch.setattr(compiler, "_llm_call_async", async_call)
        return asyncio.run(compiler.compile_short_doc(doc, source, tmp_path, "fake/m"))

    run.pages = lambda kind: {
        p.stem: frontmatter.split(p.read_text(encoding="utf-8"))[1]
        for p in (tmp_path / "wiki" / kind).iterdir()
    }
    return run


EVERY = [title for pair in PAIRS for title in pair]


@pytest.mark.parametrize("kind", ["concepts", "entities"])
@pytest.mark.parametrize("pair", PAIRS, ids=["russian", "ukrainian", "short", "at the limit"])
def test_both_pages_of_one_plan_are_written(compile_doc, kind, pair):
    outcome = compile_doc(kind, pair)

    pages = compile_doc.pages(kind)
    assert outcome.complete
    assert len(pages) == 2
    for title in pair:
        assert sum(f"Page of <{title}>" in body for body in pages.values()) == 1


@pytest.mark.parametrize("kind", ["concepts", "entities"])
@pytest.mark.parametrize("pair", PAIRS[:2], ids=["russian", "ukrainian"])
def test_a_long_name_of_a_later_document_does_not_touch_the_earlier_page(compile_doc, kind, pair):
    compile_doc(kind, pair[:1], "first")
    before = compile_doc.pages(kind)
    compile_doc(kind, pair[1:], "second")

    after = compile_doc.pages(kind)
    assert len(after) == 2
    assert before.items() <= after.items()


@pytest.mark.parametrize("kind", ["concepts", "entities"])
def test_the_same_names_in_a_later_document_find_the_same_pages(compile_doc, kind):
    for pair in PAIRS[:3]:
        compile_doc(kind, pair, "first")
    names = set(compile_doc.pages(kind))
    for pair in PAIRS[:3]:
        compile_doc(kind, pair, "second")

    pages = compile_doc.pages(kind)
    assert set(pages) == names and len(names) == 6
    # Each page was updated: the model was given the text that was there.
    for title in EVERY[:6]:
        assert any(f"Page of <{title}>. Earlier text: {title}" in body for body in pages.values())


@pytest.mark.parametrize("kind", ["concepts", "entities"])
def test_the_writer_refuses_a_second_page_for_one_file(compile_doc, kind, monkeypatch, capsys):
    """The last check, if the plan step ever lets two equal file names through."""
    monkeypatch.setattr(compiler, "_distinct_file_names", lambda groups: None)

    outcome = compile_doc(kind, PAIRS[2])

    assert not outcome.complete
    assert [*outcome.missing_concepts, *outcome.missing_entities] == ["Договор-оферта"]
    pages = compile_doc.pages(kind)
    assert list(pages) == ["Договор-оферта"]
    assert "Page of <Договор/оферта>" in pages["Договор-оферта"]
    assert "only 1 written" in capsys.readouterr().out


def test_a_name_that_could_be_written_before_keeps_its_file_name():
    name = "я" * 119  # 238 bytes, the longest name that an atomic write accepts

    assert compiler._sanitize_concept_name(name) == name


def test_the_cut_is_at_a_character_with_its_marks():
    for lead in range(12):
        slug = "a" * lead + "и\u0306" * 200
        cut = page_names.with_digest(slug, slug).rpartition("-")[0]
        assert len(cut.encode("utf-8")) <= 229
        assert cut.endswith("и\u0306") and slug.startswith(cut)
    assert not unicodedata.category(cut[0]).startswith("M")


def test_a_space_instead_of_a_hyphen_is_not_another_concept():
    update, create = [{"name": "machine-learning"}], [{"name": "machine learning"}]

    compiler._distinct_file_names([update, create])

    assert update == [{"name": "machine-learning"}]
    assert create == []


@pytest.mark.parametrize(
    "block",
    [
        "title: Attention: a mechanism\ntype: Concept\n",
        "title: Увага: механізм\nsources:\n  - a: b: c\ntags: [x\n",
    ],
)
def test_broken_frontmatter_of_a_model_is_removed(block):
    assert frontmatter.strip_generated(f"---\n{block}---\n\n# Body") == "# Body"


@pytest.mark.parametrize(
    "text",
    [
        "---\n\nУсловия: сроки: 5 дней\n\n---\n\nText",
        "---\nНазва: Договір: оренда\n---\nText",
        "---\ntitle: a: b\n\nA paragraph.\n---\nText",
    ],
)
def test_text_between_two_rules_is_not_taken_for_broken_frontmatter(text):
    assert frontmatter.strip_generated(text) == text


@pytest.mark.parametrize("kind", ["concepts", "entities"])
def test_a_page_with_the_file_name_from_before_is_updated(compile_doc, kind, tmp_path):
    (tmp_path / "wiki" / kind / "C.md").write_text(
        '---\nsources: ["summaries/old.md"]\n---\n\n# C++\n\nEarlier.\n', encoding="utf-8"
    )

    assert compile_doc(kind, ["C++"]).complete

    assert list(compile_doc.pages(kind)) == ["C"]
    text = (tmp_path / "wiki" / kind / "C.md").read_text(encoding="utf-8")
    assert "summaries/old.md" in text and "summaries/doc.md" in text
