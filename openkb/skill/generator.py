"""Generator primitive — shared abstraction for all `<kb>/output/<type>/` artifacts.

v0.3 supports ``target_type="skill"`` and ``target_type="deck"``. Both
targets route through ``openkb.agent.skill_runner.run_skill`` under the
hood; ``Generator`` is the thin wrapper that owns:

* output-path convention: ``<kb>/output/<type>/<name>/``
* safety of the current version: a run writes a draft, which takes the place of
  the current version only when the run succeeded (:mod:`openkb.skill.workspace`)
* post-run hooks: skill target regenerates ``marketplace.json``; deck
  target has no per-target hook (the producer SKILL.md's frontmatter
  ``od.deck_grammar`` already drove validation inside ``run_skill``,
  and the html-critic skill, when chained, patched the file in place)

The artifact CONTENT for each target is a ``SKILL.md`` under
``skills/`` — the dispatch here is purely the orchestration shell
(arg-routing, output path resolution, post-run hook firing).

A third target type would require editing this module (the ``Literal``
type, the ``target_type`` check in ``__init__``, the ``if/else`` in
``run``). A plug-in registry refactor is in the deferred-followups list
(score 70 in the architectural review); current ``if/else`` is
intentional v0.x scope.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Literal, Union

from openkb.config import LlmCredentialBundle
from openkb.deck import deck_dir
from openkb.deck.creator import DEFAULT_DECK_SKILL, run_deck_create
from openkb.deck.validator import ValidationResult as DeckValidationResult
from openkb.error_logins import shown_error
from openkb.locks import kb_ingest_lock
from openkb.login_links import traceback_without_logins
from openkb.skill import skill_dir
from openkb.skill.creator import run_skill_create
from openkb.skill.marketplace import regenerate_marketplace
from openkb.skill.validator import (
    ValidationResult as SkillValidationResult,
)
from openkb.skill.validator import (
    validate_skill,
)
from openkb.skill.workspace import (
    Kind,
    keep_failed_draft,
    new_draft,
    publish_draft,
    write_diff,
)

logger = logging.getLogger(__name__)


class DeckCheckError(RuntimeError):
    """The new deck failed the check. The text names files of the KB only by relative paths."""


TargetType = Literal["skill", "deck"]
AnyValidationResult = Union[SkillValidationResult, DeckValidationResult]


class Generator:
    """A v0.3 generator instance.

    Args:
        target_type: ``"skill"`` or ``"deck"``.
        name: kebab-case slug; becomes the output directory name.
        intent: natural-language description of the desired artifact.
        kb_dir: KB root.
        model: LiteLLM model name (from KB config).
        critique: (deck only) opt-in second-pass via the
            ``openkb-html-critic`` skill which patches the produced HTML
            in place. Ignored for ``target_type="skill"``.
    """

    def __init__(
        self,
        *,
        target_type: TargetType,
        name: str,
        intent: str,
        kb_dir: Path,
        model: str,
        critique: bool = False,
        skill_name: str | None = None,
        overwrite: bool = False,
        bundle: LlmCredentialBundle | None = None,
    ) -> None:
        """Args:
        skill_name: For ``target_type="deck"``, which deck skill to use.
            Defaults to :data:`openkb.deck.creator.DEFAULT_DECK_SKILL`
            (``"openkb-deck-neon"``). Ignored for skill target.
        overwrite: Replace an existing artifact of this name. Its current
            version is saved in the workspace first. ``False`` refuses.
        bundle: Optional per-request LLM credential/config bundle threaded
            down to the agent's model settings so concurrent REST requests
            for different KBs never share process-global credentials.
            ``None`` (CLI default) preserves the existing behavior.
        """
        if target_type not in ("skill", "deck"):
            raise ValueError(
                f"Unknown target_type {target_type!r}. v0.3 supports 'skill' and 'deck'."
            )
        self.target_type: TargetType = target_type
        self.name = name
        self.intent = intent
        self.kb_dir = kb_dir
        self.model = model
        self.critique = critique
        self.skill_name = skill_name or DEFAULT_DECK_SKILL
        self.overwrite = overwrite
        self.bundle = bundle
        self.output_dir = (
            deck_dir(kb_dir, name) if target_type == "deck" else skill_dir(kb_dir, name)
        )
        self.validation: AnyValidationResult | None = None
        self.previous_version: Path | None = None

    async def run(self) -> Path:
        """Execute the generator. Returns the path to the produced artifact.

        Side-effects, in order: compile into a draft → put the draft in the
        place of the current version, which is saved → (skill only) validate and
        publish the manifest. ``self.validation`` holds the result so callers can
        surface issues without re-running the validator. For deck target,
        validation runs inside ``run_skill`` via the producing skill's
        frontmatter-declared grammar; we propagate it up.

        Every failure is a ``RuntimeError`` with a text for the user, and leaves
        the current version and its history as they were.
        """
        kind: Kind = "skills" if self.target_type == "skill" else "decks"
        with new_draft(self.kb_dir, self.name, kind, overwrite=self.overwrite) as draft:
            try:
                await self._create(draft)
            except Exception as exc:
                logger.debug("%s run failed\n%s", self.target_type, traceback_without_logins(exc))
                text = shown_error(exc)
                if not isinstance(exc, RuntimeError):
                    text = f"{type(exc).__name__}: {text}"
                raise RuntimeError(text.rstrip(".") + "." + self._unchanged()) from exc
            if (
                self.target_type == "deck"
                and self.validation is not None
                and self.validation.errors
                and self.output_dir.exists()
            ):
                failed = keep_failed_draft(self.kb_dir, self.name, kind, draft)
                raise DeckCheckError(
                    f"The new deck failed validation: {' '.join(self.validation.errors)} "
                    f"It is in {failed.relative_to(self.kb_dir).as_posix()}/." + self._unchanged()
                )
            # Taking the lock can wait for a running add: not in the event loop.
            # A cancelled run waits for the swap, so the draft is not removed
            # from under it.
            publish = asyncio.ensure_future(asyncio.to_thread(self._publish, kind, draft))
            try:
                await asyncio.shield(publish)
            except asyncio.CancelledError:
                await publish
                raise
        return self.output_dir

    def require_good_deck(self) -> None:
        """Raise ``DeckCheckError`` for a first deck that was kept although it failed the check."""
        if self.target_type == "deck" and self.validation is not None and self.validation.errors:
            raise DeckCheckError(
                f"The deck failed validation: {' '.join(self.validation.errors)} "
                f"It is in {self.output_dir.relative_to(self.kb_dir).as_posix()}/."
            )

    async def _create(self, draft: Path) -> None:
        if self.target_type == "skill":
            await run_skill_create(
                kb_dir=self.kb_dir,
                skill_name=self.name,
                intent=self.intent,
                model=self.model,
                skill_root=draft,
                bundle=self.bundle,
            )
            main_file = draft / "SKILL.md"
        else:
            deck_result = await run_deck_create(
                kb_dir=self.kb_dir,
                deck_name=self.name,
                intent=self.intent,
                model=self.model,
                critique=self.critique,
                skill_name=self.skill_name,
                deck_root=draft,
                bundle=self.bundle,
            )
            # Use its validation if present; ``None`` when the skill didn't
            # declare a grammar to validate against.
            self.validation = deck_result.validation
            main_file = draft / "index.html"
        # The draft was empty, so this file is from this run.
        if not main_file.is_file():
            raise RuntimeError(f"The run ended without writing {main_file.name}.")

    def _publish(self, kind: Kind, draft: Path) -> None:
        with kb_ingest_lock(self.kb_dir / ".openkb"):
            saved = publish_draft(self.kb_dir, self.name, kind, draft)
            self.previous_version = saved
            if self.target_type == "deck":
                return
            if saved is not None:
                try:
                    write_diff(saved, self.output_dir, saved / "diff.md")
                except Exception as exc:  # diff is best-effort; never block success
                    logger.debug("diff generation failed: %s", exc, exc_info=True)
            self.validation = validate_skill(self.output_dir)
            regenerate_marketplace(self.kb_dir)

    def _unchanged(self) -> str:
        if not self.output_dir.exists():
            return ""
        return f" The current {self.output_dir.relative_to(self.kb_dir).as_posix()}/ is unchanged."
