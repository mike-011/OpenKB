"""Thin CLI/Generator wrapper around any deck-producing skill.

The actual deck generation lives in skill packages — by default
``skills/openkb-deck-neon/SKILL.md``, but the caller may pass
``skill_name`` to route to a different one (e.g.
``deck-guizang-editorial`` from open-design). Skill execution runs
through :func:`openkb.agent.skill_runner.run_skill`, which also handles
output-path templating and post-run validation based on the skill's
``od:`` frontmatter.

This module exists only to:

* expose the deck CLI's ``critique`` flag as a second skill call
  (``openkb-html-critic``) chained after the producer skill,
* surface a clean ``Path``-returning interface for callers that don't
  care about skill plumbing.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from openkb.agent.skill_runner import (
    MAX_TURNS,
    MAX_TURNS_WITH_CRITIQUE,
    SkillNotFoundError,
    SkillRunResult,
    run_skill,
)
from openkb.config import LlmCredentialBundle
from openkb.deck import deck_dir, decks_root
from openkb.deck.external_refs import with_network_policy
from openkb.deck.validator import (
    ValidationResult,
    count_filled_slides,
    count_slides,
    grammar_of,
    validate_deck,
)
from openkb.error_logins import shown_error
from openkb.locks import atomic_write_bytes, atomic_write_text
from openkb.login_links import traceback_without_logins
from openkb.skill.workspace import new_draft, publish_draft

logger = logging.getLogger(__name__)

DEFAULT_DECK_SKILL = "openkb-deck-neon"
"""Skill name routed to when the CLI / chat doesn't pass ``--skill``."""

CRITIC_SKILL = "openkb-html-critic"
"""Skill chained after the producer when ``--critique`` is set."""

CRITIC_MAX_TURNS = 40
"""Critic is read-and-patch, not authoring; converges fast."""


async def run_deck_create(
    *,
    kb_dir: Path,
    deck_name: str,
    intent: str,
    model: str,
    critique: bool,
    skill_name: str = DEFAULT_DECK_SKILL,
    deck_root: Path | None = None,
    bundle: LlmCredentialBundle | None = None,
) -> SkillRunResult:
    """Compile a single deck from the KB's wiki via the chosen skill.

    Args:
        skill_name: Which deck skill to run. Defaults to the built-in
            ``openkb-deck-neon``. Pass ``"deck-guizang-editorial"``
            etc. to route to a third-party skill installed under
            ``~/.openkb/skills/``.
        deck_root: The folder to write to, inside ``output/decks/``;
            ``output/decks/<deck_name>`` by default.

    Returns the :class:`SkillRunResult` from the producer skill (carries
    ``output_path`` and ``validation`` populated by ``run_skill`` per
    the skill's frontmatter contract).

    Raises ``RuntimeError`` if the skill is missing, hits the turn cap,
    doesn't write its declared output path, or declares another path than
    ``index.html`` of the deck.

    When ``critique=True`` the html-critic skill runs as a second pass
    on the produced file. Its result is checked like the deck itself. A
    critic that is missing, fails or makes the deck worse is a soft failure:
    the deck ships as it was before, with a warning.
    """
    # Ensure the conventional deck dir exists. Skills that use
    # output_path_template = "output/decks/{slug}/index.html" need this;
    # skills that pick their own location won't be hindered.
    deck_root = deck_root or deck_dir(kb_dir, deck_name)
    deck_root.mkdir(parents=True, exist_ok=True)
    index = (deck_root / "index.html").resolve()

    try:
        result = await run_skill(
            skill_name=skill_name,
            intent=intent,
            kb_dir=kb_dir,
            model=model,
            slug=deck_root.relative_to(decks_root(kb_dir)).as_posix(),
            max_turns=MAX_TURNS_WITH_CRITIQUE if critique else MAX_TURNS,
            output_file=index,
            bundle=bundle,
        )
    except SkillNotFoundError as exc:
        raise RuntimeError(
            f"Deck skill {skill_name!r} is not installed. "
            f"Drop a SKILL.md into ~/.openkb/skills/{skill_name}/ (or "
            f"<kb>/skills/{skill_name}/) and re-run."
        ) from exc

    if critique:
        try:
            await _critique(index, intent, kb_dir, model, result, bundle)
        except SkillNotFoundError:
            # Critic missing is non-fatal — the unpatched deck still ships.
            pass

    # Last, so that the critic cannot drop it: a policy inside the file that
    # stops requests the validator cannot see, such as those of a script.
    html = index.read_text(encoding="utf-8", errors="replace")
    atomic_write_text(index, with_network_policy(html))

    return result


async def critique_deck(*, kb_dir: Path, deck_name: str, model: str) -> Path | None:
    """Let the critic patch a finished deck, by the rules of a new version of it.

    Returns the folder with the version from before, or ``None`` if the critic
    changed nothing. Raises ``RuntimeError``, and leaves the deck as it is, when
    the critic is missing, fails or makes the deck worse, or when another run is
    writing this deck.
    """
    current = deck_dir(kb_dir, deck_name)
    with new_draft(kb_dir, deck_name, "decks", overwrite=True) as draft:
        shutil.copytree(current, draft, dirs_exist_ok=True)
        index = (draft / "index.html").resolve()
        old = index.read_bytes()
        result = SkillRunResult(skill_name=CRITIC_SKILL)
        await _critique(index, "(not known)", kb_dir, model, result, None)
        if result.validation is not None:
            raise RuntimeError(" ".join(result.validation.warnings))
        html = index.read_text(encoding="utf-8", errors="replace")
        atomic_write_text(index, with_network_policy(html))
        if index.read_bytes() == old:
            return None
        return publish_draft(kb_dir, deck_name, "decks", draft)


async def _critique(
    index: Path,
    intent: str,
    kb_dir: Path,
    model: str,
    result: SkillRunResult,
    bundle: LlmCredentialBundle | None,
) -> None:
    """Let the critic patch the checked deck; keep the deck if it gets worse."""
    checked = index.read_bytes()
    critic_intent = (
        f"Critique and patch the HTML deck at: {index.relative_to(kb_dir.resolve())}\n"
        f"Original user brief (for context, do NOT change content):\n{intent}"
    )
    old = checked.decode("utf-8", errors="replace")
    # The skill is not known for a finished deck: the critic must not break the
    # rules that the deck kept (#796).
    grammar = result.metadata.get("deck_grammar") or grammar_of(old)
    before = result.validation or validate_deck(index.parent, grammar=grammar)
    try:
        await run_skill(
            skill_name=CRITIC_SKILL,
            intent=critic_intent,
            kb_dir=kb_dir,
            model=model,
            max_turns=CRITIC_MAX_TURNS,
            output_file=index,
            bundle=bundle,
        )
        after = validate_deck(index.parent, grammar=grammar)
        new = index.read_text(encoding="utf-8", errors="replace")
        cut_off = "</html" in old.lower() and "</html" not in new.lower()
        if len(after.errors) > len(before.errors):
            problem = "its result failed the check: " + " ".join(after.errors)
        elif cut_off or count_slides(new) < count_slides(old):
            problem = "its result was cut off or had fewer slides"
        elif count_filled_slides(new) < count_filled_slides(old):
            problem = "its result had slides without content"
        else:
            if result.validation is not None:
                result.validation = after
            return
    except SkillNotFoundError:
        raise
    except Exception as exc:
        logger.debug("critic failed\n%s", traceback_without_logins(exc))
        problem = f"it failed: {shown_error(exc)}"
    atomic_write_bytes(index, checked)
    if result.validation is None:
        result.validation = ValidationResult()
    result.validation.warnings.append(f"The critic changed nothing, {problem}")
