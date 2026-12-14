"""Wiki index and cross-page links.

Markdown H2 section editing behind ``index.md``'s canonical layout, the
document/concept/entity entries written there, and the bidirectional
wikilinks between summaries and concept/entity pages. Extracted from
``openkb/agent/compiler.py`` (issue #225).
"""

from __future__ import annotations

import logging
from pathlib import Path

from openkb.agent.wiki_pages import _prepend_source_to_frontmatter
from openkb.locks import atomic_write_text
from openkb.schema import INDEX_SEED

logger = logging.getLogger(__name__)


def _iter_h2_headings(lines: list[str]) -> list[tuple[int, str]]:
    """Return ``[(line_index, normalized_heading), ...]`` for every ATX H2.

    A line counts as H2 when it starts with ``"## "`` (two hashes + space).
    ``normalized_heading`` is the line with trailing whitespace stripped, so
    ``"## Documents "`` normalizes to ``"## Documents"`` — letting callers
    use exact-string comparison without tripping on stray whitespace.

    Used by ``_get_section_bounds`` so heading lookup and the next-section
    boundary share one scan and one normalization rule.
    """
    return [(i, line.rstrip()) for i, line in enumerate(lines) if line.startswith("## ")]


def _get_section_bounds(lines: list[str], heading: str) -> tuple[int, int] | None:
    """Return the [start, end) bounds for a Markdown H2 section.

    Uses ``_iter_h2_headings`` so the same H2 detection that finds the
    target heading also determines the section's end (the next H2). A
    drifted ``"## Documents "`` matches ``"## Documents"`` because both
    sides are normalized.
    """
    headings = _iter_h2_headings(lines)
    for k, (idx, normalized) in enumerate(headings):
        if normalized == heading:
            start = idx + 1
            end = headings[k + 1][0] if k + 1 < len(headings) else len(lines)
            return start, end
    return None


def _ensure_h2_section(lines: list[str], heading: str, *, quiet: bool = False) -> None:
    """Ensure an H2 section ``heading`` exists in ``lines``; append if missing.

    Recovers from hand-edited or drifted index.md files where the expected
    section was removed or renamed — without this, downstream inserts would
    silently no-op and entries would be dropped.

    ``quiet=True`` suppresses the drift warning. Use it when adding a section
    is the normal, expected operation (e.g. a backlink helper creating a
    ``## Related Documents`` / ``## Entities`` section on a page for the first
    time), as opposed to repairing a drifted index.
    """
    if _get_section_bounds(lines, heading) is not None:
        return
    if not quiet:
        logger.warning(
            "Wiki page is missing %r section; appending it. "
            "Check whether the file was hand-edited away from the canonical layout.",
            heading,
        )
    while lines and lines[-1] == "":
        lines.pop()
    if lines:
        lines.append("")
    lines.append(heading)
    lines.append("")


def _ensure_h2_section_before(
    lines: list[str],
    heading: str,
    before: str,
) -> None:
    """Ensure H2 ``heading`` exists, inserting it just before ``before``.

    If ``heading`` is already present, no-op. If ``before`` is absent, fall
    back to :func:`_ensure_h2_section` (append at end). This keeps the
    canonical index order (e.g. ``## Entities`` ahead of ``## Explorations``)
    when recovering an older index.md that predates the section.
    """
    if _get_section_bounds(lines, heading) is not None:
        return
    before_bounds = _get_section_bounds(lines, before)
    if before_bounds is None:
        _ensure_h2_section(lines, heading)
        return
    # ``start`` is the line after the ``before`` heading; insert the new
    # section (heading + blank line) right before that heading line.
    insert_at = before_bounds[0] - 1
    logger.warning(
        "Wiki index is missing %r section; inserting it before %r. "
        "Check whether the file was hand-edited away from the canonical layout.",
        heading,
        before,
    )
    lines[insert_at:insert_at] = [heading, ""]


def _section_contains_link(lines: list[str], heading: str, link: str) -> bool:
    """Check whether an index entry already exists inside the named section."""
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, end = bounds
    entry_prefix = f"- {link}"
    return any(line.startswith(entry_prefix) for line in lines[start:end])


def _replace_section_entry(lines: list[str], heading: str, link: str, entry: str) -> bool:
    """Replace the first matching entry within a specific section."""
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, end = bounds
    entry_prefix = f"- {link}"
    for i in range(start, end):
        if lines[i].startswith(entry_prefix):
            lines[i] = entry
            return True
    return False


def _insert_section_entry(lines: list[str], heading: str, entry: str) -> bool:
    """Insert a new entry at the top of a specific section."""
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, _ = bounds
    lines.insert(start, entry)
    return True


def _remove_section_entry(lines: list[str], heading: str, link: str) -> bool:
    """Remove the first entry whose line starts with ``- {link}`` in the named
    section. Returns True if an entry was removed.

    Matching is intentionally strict (prefix-only, matching the canonical
    bullet form written by ``_insert_section_entry`` and friends). An earlier
    substring fallback could wrongly delete sibling bullets whose brief text
    referenced the removed link.
    """
    bounds = _get_section_bounds(lines, heading)
    if bounds is None:
        return False

    start, end = bounds
    entry_prefix = f"- {link}"
    for i in range(start, end):
        if lines[i].startswith(entry_prefix):
            del lines[i]
            return True
    return False


def _add_related_link(
    wiki_dir: Path,
    slug: str,
    doc_name: str,
    source_file: str,
    page_dir: str = "concepts",
) -> bool:
    """Add a cross-reference link to an existing page (no LLM call).

    Works for any page directory (``concepts`` or ``entities``). Returns True
    when the page exists (whether or not a link was added), so callers can
    track which related slugs are real pages. The standalone ``See also:``
    paragraph it writes is symmetric with ``remove_doc_from_pages``' cleanup.
    """
    path = wiki_dir / page_dir / f"{slug}.md"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    link = f"[[summaries/{doc_name}]]"
    if link in text:
        return True

    if source_file not in text:
        text = _prepend_source_to_frontmatter(text, source_file)

    text += f"\n\nSee also: {link}"
    atomic_write_text(path, text)
    return True


def _backlink_summary_pages(
    wiki_dir: Path,
    doc_name: str,
    slugs: list[str],
    *,
    page_dir: str,
    section: str,
) -> None:
    """Append missing ``[[{page_dir}/slug]]`` wikilinks to the summary page.

    Closes the bidirectional link the pages already hold toward the summary,
    inserting them under ``section`` (created if absent). Shared by the
    concept and entity summary-backlink wrappers below.
    """
    summary_path = wiki_dir / "summaries" / f"{doc_name}.md"
    if not summary_path.exists():
        return

    text = summary_path.read_text(encoding="utf-8")
    missing = [slug for slug in slugs if f"[[{page_dir}/{slug}]]" not in text]
    if not missing:
        return

    lines = text.split("\n")
    _ensure_h2_section(lines, section, quiet=True)
    for slug in reversed(missing):
        _insert_section_entry(lines, section, f"- [[{page_dir}/{slug}]]")
    atomic_write_text(summary_path, "\n".join(lines))


def _backlink_pages(
    wiki_dir: Path,
    doc_name: str,
    slugs: list[str],
    *,
    page_dir: str,
) -> None:
    """Append the source summary wikilink to each page under '## Related
    Documents'. Shared by the concept and entity page-backlink wrappers."""
    link = f"[[summaries/{doc_name}]]"
    pages_dir = wiki_dir / page_dir

    for slug in slugs:
        path = pages_dir / f"{slug}.md"
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        if link in text:
            continue
        lines = text.split("\n")
        _ensure_h2_section(lines, "## Related Documents", quiet=True)
        _insert_section_entry(lines, "## Related Documents", f"- {link}")
        atomic_write_text(path, "\n".join(lines))


def _backlink_summary(wiki_dir: Path, doc_name: str, concept_slugs: list[str]) -> None:
    """Link the summary page back to every related concept (no LLM call)."""
    _backlink_summary_pages(
        wiki_dir,
        doc_name,
        concept_slugs,
        page_dir="concepts",
        section="## Related Concepts",
    )


def _backlink_concepts(wiki_dir: Path, doc_name: str, concept_slugs: list[str]) -> None:
    """Link every related concept page back to the source summary (no LLM call)."""
    _backlink_pages(wiki_dir, doc_name, concept_slugs, page_dir="concepts")


def _backlink_summary_entities(wiki_dir: Path, doc_name: str, entity_slugs: list[str]) -> None:
    """Link the summary page back to every related entity under '## Entities'."""
    _backlink_summary_pages(
        wiki_dir,
        doc_name,
        entity_slugs,
        page_dir="entities",
        section="## Entities",
    )


def _backlink_entities(wiki_dir: Path, doc_name: str, entity_slugs: list[str]) -> None:
    """Link every related entity page back to the source summary (no LLM call)."""
    _backlink_pages(wiki_dir, doc_name, entity_slugs, page_dir="entities")


def _update_index(
    wiki_dir: Path,
    doc_name: str,
    concept_names: list[str],
    doc_brief: str = "",
    concept_briefs: dict[str, str] | None = None,
    doc_type: str = "short",
    entity_names: list[str] | None = None,
    entity_meta: dict[str, tuple[str, str]] | None = None,
) -> None:
    """Append document and concept entries to index.md.

    When ``doc_brief`` or entries in ``concept_briefs`` are provided, entries
    are written as ``- [[link]] (type) — brief text``. Existing entries are
    detected within their own section by exact entry prefix and skipped to
    avoid duplicates.
    ``doc_type`` is ``"short"`` or ``"pageindex"`` — shown in the entry so the
    query agent knows how to access detailed content.
    """
    if concept_briefs is None:
        concept_briefs = {}

    index_path = wiki_dir / "index.md"
    if not index_path.exists():
        atomic_write_text(index_path, INDEX_SEED)

    lines = index_path.read_text(encoding="utf-8").split("\n")

    _ensure_h2_section(lines, "## Documents")
    if concept_names:
        _ensure_h2_section(lines, "## Concepts")

    doc_link = f"[[summaries/{doc_name}]]"
    if not _section_contains_link(lines, "## Documents", doc_link):
        doc_entry = f"- {doc_link} ({doc_type})"
        if doc_brief:
            doc_entry += f" — {doc_brief}"
        _insert_section_entry(lines, "## Documents", doc_entry)

    for name in concept_names:
        concept_link = f"[[concepts/{name}]]"
        concept_entry = f"- {concept_link}"
        if name in concept_briefs:
            concept_entry += f" — {concept_briefs[name]}"
        if _section_contains_link(lines, "## Concepts", concept_link):
            if name in concept_briefs:
                _replace_section_entry(lines, "## Concepts", concept_link, concept_entry)
        else:
            _insert_section_entry(lines, "## Concepts", concept_entry)

    entity_names = entity_names or []
    entity_meta = entity_meta or {}
    if entity_names:
        # Keep canonical order: Entities sits before Explorations. On an older
        # index.md that predates the Entities section, plain ``_ensure_h2_section``
        # would append it after Explorations.
        _ensure_h2_section_before(lines, "## Entities", "## Explorations")
    for name in entity_names:
        link = f"[[entities/{name}]]"
        # Callers always populate entity_meta alongside entity_names; the
        # default is a defensive fallback, never hit in practice.
        etype, brief = entity_meta.get(name, ("other", ""))
        entry = f"- {link} ({etype})"
        if brief:
            entry += f" — {brief}"
        if _section_contains_link(lines, "## Entities", link):
            _replace_section_entry(lines, "## Entities", link, entry)
        else:
            _insert_section_entry(lines, "## Entities", entry)

    atomic_write_text(index_path, "\n".join(lines))
