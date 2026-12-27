"""Small findings of review part 3 (#612)."""

from __future__ import annotations

import asyncio
import json
import re

import pytest

import openkb.agent.compiler as compiler
from openkb import frontmatter

TWO_RULES = "---\n\n# Title\n\nFirst part.\n\n---\n\nSecond part.\n"


def _body(path) -> str:
    return frontmatter.split(path.read_text(encoding="utf-8"))[1]


def test_text_between_two_horizontal_rules_is_kept_in_a_concept(tmp_path):
    compiler._write_concept(tmp_path, "x", TWO_RULES, "summaries/doc.md", False)

    assert "First part." in _body(tmp_path / "concepts" / "x.md")


def test_text_between_two_horizontal_rules_is_kept_in_an_entity_and_a_summary(tmp_path):
    compiler._write_entity(tmp_path, "x", TWO_RULES, "summaries/doc.md", False)
    compiler._write_summary(tmp_path, "doc", TWO_RULES)

    assert "First part." in _body(tmp_path / "entities" / "x.md")
    assert "First part." in _body(tmp_path / "summaries" / "doc.md")


def test_frontmatter_that_a_model_added_is_still_removed(tmp_path):
    compiler._write_concept(
        tmp_path, "x", '---\ntype: "Concept"\n---\n\nBody', "summaries/doc.md", False
    )

    text = (tmp_path / "concepts" / "x.md").read_text(encoding="utf-8")
    assert text.count("type:") == 1
    assert _body(tmp_path / "concepts" / "x.md").strip() == "Body"


@pytest.mark.parametrize(
    "text",
    [
        "----\na: 1\n----\nbody",
        "---|---\na|b\n---|---\n",
        "--- title\na: 1\n---\nbody",
        "---\na: 1\n----\n",
    ],
)
def test_split_needs_delimiter_lines_of_their_own(text):
    assert frontmatter.split(text) is None


@pytest.mark.parametrize(
    ("text", "block"),
    [
        ("---\na: 1\n---\nbody", "---\na: 1\n---\n"),
        ("---\na: 1\n---", "---\na: 1\n---"),
        ("---\n---\nbody", "---\n---\n"),
        ("---\r\na: 1\r\n---\r\nbody", "---\r\na: 1\r\n---\r\n"),
        ('---\na: "x\n--- y"\n---\nbody', '---\na: "x\n--- y"\n---\n'),
    ],
)
def test_split_is_lossless(text, block):
    parts = frontmatter.split(text)

    assert parts is not None and parts[0] == block
    assert parts[0] + parts[1] == text


def test_a_very_long_name_is_shortened_to_a_valid_file_name(tmp_path):
    name = "я" * 300

    compiler._write_concept(tmp_path, name, "Body", "summaries/doc.md", False)
    compiler._write_entity(tmp_path, name, "Body", "summaries/doc.md", False)

    slug = compiler._sanitize_concept_name(name)
    assert len(slug.encode("utf-8")) <= 238 and slug.startswith("я" * 100)
    assert compiler._sanitize_concept_name(slug) == slug
    assert (tmp_path / "concepts" / f"{slug}.md").exists()
    assert (tmp_path / "entities" / f"{slug}.md").exists()
    assert compiler._sanitize_concept_name("attention") == "attention"


def test_valid_entity_type_does_not_raise_on_other_shapes():
    valid = frozenset({"organization", "other"})

    assert compiler._valid_entity_type({"type": "organization"}, valid) == "organization"
    assert compiler._valid_entity_type({"type": ["organization"]}, valid) is None
    assert compiler._valid_entity_type({"type": {"a": 1}}, valid) is None
    assert compiler._valid_entity_type({"type": "unknown"}, valid) is None
    assert compiler._valid_entity_type(None, valid) is None


def test_names_with_the_same_file_name_get_distinct_names():
    update = [{"name": "A-B", "title": "A-B"}]
    create = [{"name": "A/B", "title": "A/B"}, {"name": "A&B"}, {"name": "a-b"}, {"name": "go"}]

    compiler._distinct_file_names([update, create])

    assert update == [{"name": "A-B", "title": "A-B"}]
    assert [item.get("title") for item in create] == ["A/B", "A&B", None, None]
    names = [item["name"] for item in create]
    assert re.fullmatch(r"A-B-[0-9a-f]{8}", names[0]) and re.fullmatch(r"A-B-[0-9a-f]{8}", names[1])
    assert names[0] != names[1]
    # "a-b" is another file on Linux; it is not a repeat of "A-B".
    assert names[2:] == ["a-b", "go"]


@pytest.mark.parametrize(
    ("name", "file_name"),
    [
        ("C++", "Cpp"),
        ("c++", "cpp"),
        ("C#", "Csharp"),
        ("F#", "Fsharp"),
        ("C", "C"),
        ("Google+", "Googleplus"),
        ("g++ compiler", "gpp-compiler"),
        ("#1 priority", "1-priority"),
        ("A + B", "A---B"),
        ("Мова C#", "Мова-Csharp"),
        ("C#/.NET", "Csharp--NET"),
        # Between two words the sign is not a part of the name: as before.
        ("Фаза#2", "Фаза-2"),
        ("Кафе+бар", "Кафе-бар"),
        ("Чай+їжа", "Чай-їжа"),
        ("C++17", "C--17"),
        ("attention", "attention"),
    ],
)
def test_signs_that_belong_to_a_name_stay_readable(name, file_name):
    assert compiler._sanitize_concept_name(name) == file_name


def test_a_repeated_name_is_dropped():
    create = [{"name": "attention"}, {"name": "other"}, {"name": "attention"}]

    compiler._distinct_file_names([create])

    assert create == [{"name": "attention"}, {"name": "other"}]


def test_compile_writes_both_pages_and_an_entity_with_a_list_type(tmp_path, monkeypatch):
    kb_dir = tmp_path
    (kb_dir / ".openkb").mkdir()
    (kb_dir / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    for name in ("sources", "summaries", "concepts", "entities"):
        (kb_dir / "wiki" / name).mkdir(parents=True)
    source = kb_dir / "wiki" / "sources" / "doc.md"
    source.write_text("text", encoding="utf-8")
    monkeypatch.setattr(compiler, "_max_input_tokens", lambda model: None)
    plan = {
        "concepts": {
            "create": [{"name": "C++", "title": "C++"}, {"name": "C#", "title": "C#"}],
            "update": [],
            "related": [],
        },
        "entities": {
            "create": [{"name": "acme", "title": "Acme", "type": "organization"}],
            "update": [],
            "related": [],
        },
    }

    def sync_call(model, messages, step, *args, **kwargs):
        if step == "concepts-plan":
            return json.dumps(plan)
        return json.dumps({"description": "d", "content": "S"}) if step == "summary" else "S"

    async def async_call(model, messages, step, *args, **kwargs):
        if step.startswith("entity"):
            return json.dumps({"description": "d", "type": ["organization"], "content": "Acme"})
        return json.dumps({"description": "d", "content": f"Page for {step}"})

    monkeypatch.setattr(compiler, "_llm_call", sync_call)
    monkeypatch.setattr(compiler, "_llm_call_async", async_call)

    outcome = asyncio.run(compiler.compile_short_doc("doc", source, kb_dir, "fake/m"))

    assert outcome is not None and outcome.complete
    pages = sorted(p.name for p in (kb_dir / "wiki" / "concepts").iterdir())
    assert pages == ["Cpp.md", "Csharp.md"]
    assert 'type: "Organization"' in (kb_dir / "wiki" / "entities" / "acme.md").read_text("utf-8")
