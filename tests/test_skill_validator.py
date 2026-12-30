"""Unit tests for openkb.skill.validator — pure-Python structural checks
on a compiled skill directory. No LLM, no network."""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb.skill.validator import (
    DESCRIPTION_MAX_CHARS,
    REFERENCE_MAX_BYTES,
    SKILL_MD_MAX_BYTES,
    validate_skill,
)

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _write_skill(
    parent: Path,
    name: str,
    *,
    frontmatter: str | None = "default",
    body: str = "# body\n",
    refs: dict[str, str] | None = None,
    scripts: dict[str, str] | None = None,
    skill_md_bytes: int | None = None,
) -> Path:
    """Create a skill directory with the requested contents.

    frontmatter:
      "default" -> a valid minimal frontmatter with matching name + long desc
      str       -> use that exact frontmatter block (between --- markers)
      None      -> write the body with NO frontmatter at all
    """
    skill_dir = parent / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    if frontmatter == "default":
        fm = f"name: {name}\ndescription: A useful and descriptive skill activation signal."
    else:
        fm = frontmatter

    if fm is None:
        text = body
    else:
        text = f"---\n{fm}\n---\n\n{body}"

    if skill_md_bytes is not None:
        text = text + ("x" * skill_md_bytes)
    (skill_dir / "SKILL.md").write_text(text, encoding="utf-8")

    if refs:
        refs_dir = skill_dir / "references"
        refs_dir.mkdir(exist_ok=True)
        for relpath, content in refs.items():
            target = refs_dir / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    if scripts:
        scripts_dir = skill_dir / "scripts"
        scripts_dir.mkdir(exist_ok=True)
        for relpath, content in scripts.items():
            target = scripts_dir / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    return skill_dir


GOOD_DESCRIPTION = "description: A nice long description here."


# ---------------------------------------------------------------------------
# skills without a fault
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        pytest.param({}, id="minimal"),
        pytest.param(
            {"body": "See [[references/topic.md]].\n", "refs": {"topic.md": "# topic\n"}},
            id="link-to-a-reference",
        ),
        pytest.param(
            {"body": "See [[references/topic]].\n", "refs": {"topic.md": "# topic\n"}},
            id="link-without-md",
        ),
        # Path.suffix would take ".v2" for the suffix and not add the ".md".
        pytest.param(
            {"body": "See [[references/api.v2]].\n", "refs": {"api.v2.md": "# api v2\n"}},
            id="link-without-md-to-a-name-with-a-dot",
        ),
    ],
)
def test_valid_skill_passes(tmp_path, content):
    result = validate_skill(_write_skill(tmp_path, "demo-skill", **content))
    assert result.passed
    assert result.errors == []
    assert result.warnings == []


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


def test_skill_directory_missing(tmp_path):
    result = validate_skill(tmp_path / "nope")
    assert not result.passed
    assert any("does not exist" in e for e in result.errors)


def test_missing_skill_md(tmp_path):
    sd = tmp_path / "empty-skill"
    sd.mkdir()
    result = validate_skill(sd)
    assert not result.passed
    assert any("SKILL.md" in e for e in result.errors)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        # frontmatter
        pytest.param("demo", {"frontmatter": None}, "no YAML frontmatter", id="no-frontmatter"),
        pytest.param(
            "demo",
            {"frontmatter": "name: : : bad\n  - oops\n["},
            "not valid YAML",
            id="malformed-yaml",
        ),
        pytest.param("demo", {"frontmatter": "- one\n- two"}, "mapping", id="yaml-list"),
        # name
        pytest.param(
            "demo", {"frontmatter": GOOD_DESCRIPTION}, "required field 'name:'", id="no-name"
        ),
        pytest.param(
            "demo",
            {"frontmatter": f"name: other-name\n{GOOD_DESCRIPTION}"},
            "doesn't match directory",
            id="name-of-another-directory",
        ),
        pytest.param("BadName", {}, "kebab-case", id="upper-case-name"),
        pytest.param("bad_name", {}, "kebab-case", id="underscore-in-name"),
        # description
        pytest.param(
            "demo", {"frontmatter": "name: demo"}, "required field 'description:'", id="no-desc"
        ),
        pytest.param(
            "demo",
            {"frontmatter": f"name: demo\ndescription: {'x' * (DESCRIPTION_MAX_CHARS + 1)}"},
            f"max is {DESCRIPTION_MAX_CHARS} chars",
            id="description-too-long",
        ),
        # The activation parser breaks on < and >.
        pytest.param(
            "demo",
            {"frontmatter": "name: demo\ndescription: Reason about <transformers> here."},
            "'<' or '>'",
            id="angle-brackets-in-description",
        ),
        # file sizes
        pytest.param(
            "demo",
            {"skill_md_bytes": SKILL_MD_MAX_BYTES + 1},
            f"max is {SKILL_MD_MAX_BYTES} bytes",
            id="skill-md-too-big",
        ),
        pytest.param(
            "demo",
            {"refs": {"huge.md": "y" * (REFERENCE_MAX_BYTES + 1)}},
            f"huge.md is {REFERENCE_MAX_BYTES + 1} bytes",
            id="reference-too-big",
        ),
        # links
        pytest.param(
            "demo",
            {"body": "See [[references/missing.md]].\n"},
            "missing.md doesn't exist",
            id="link-to-a-missing-reference",
        ),
        # SKILL.md exists, but it is not below references/.
        pytest.param(
            "demo",
            {"body": "See [[references/../SKILL]].\n", "refs": {"topic.md": "# topic\n"}},
            "outside the references/",
            id="link-out-of-references",
        ),
        # The producer's wiki does not ship with the skill: such links are dead
        # on the consumer's machine.
        pytest.param(
            "demo",
            {"body": "See [[concepts/attention]].\n"},
            "foreign wikilinks (concepts)",
            id="link-to-concepts",
        ),
        pytest.param(
            "demo",
            {"body": "See [[summaries/paper]].\n"},
            "foreign wikilinks (summaries)",
            id="link-to-summaries",
        ),
        pytest.param(
            "demo",
            {"body": "Quote from [[sources/book#page-12]].\n"},
            "foreign wikilinks (sources)",
            id="link-to-sources",
        ),
        pytest.param(
            "demo",
            {"refs": {"depth.md": "Link to [[concepts/foo]].\n"}},
            "depth.md contains foreign wikilinks",
            id="foreign-link-in-a-reference",
        ),
    ],
)
def test_fault_is_an_error(tmp_path, name, content, message):
    result = validate_skill(_write_skill(tmp_path, name, **content))
    assert not result.passed
    assert any(message in e for e in result.errors), result.errors


# ---------------------------------------------------------------------------
# warnings: the skill passes, but not under --strict
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frontmatter", "message"),
    [
        pytest.param("name: demo\ndescription: too short", "too short", id="short-description"),
        pytest.param(
            f"name: demo\n{GOOD_DESCRIPTION}\nrandom_key: foo", "unknown keys", id="unknown-key"
        ),
    ],
)
def test_small_fault_is_only_a_warning(tmp_path, frontmatter, message):
    result = validate_skill(_write_skill(tmp_path, "demo", frontmatter=frontmatter))
    assert result.errors == []
    assert result.passed
    assert not result.passed_strict
    assert any(message in w for w in result.warnings)


# ---------------------------------------------------------------------------
# scripts/ imports — strict mode only
# ---------------------------------------------------------------------------


def test_scripts_stdlib_only_no_warning(tmp_path):
    sd = _write_skill(
        tmp_path,
        "stdlib-script",
        scripts={"do.py": "import os\nimport sys\nfrom pathlib import Path\n"},
    )
    result = validate_skill(sd, strict=True)
    assert result.passed_strict, (result.errors, result.warnings)


def test_scripts_non_stdlib_warning_only_in_strict(tmp_path):
    sd = _write_skill(
        tmp_path,
        "requests-script",
        scripts={"fetch.py": "import requests\nimport os\n"},
    )

    # Non-strict: no warning surfaced (we still pass).
    result = validate_skill(sd, strict=False)
    assert result.passed
    assert result.warnings == []

    # Strict: warning surfaced, fails strict.
    result = validate_skill(sd, strict=True)
    assert result.passed  # no errors
    assert not result.passed_strict
    assert any("requests" in w for w in result.warnings)
