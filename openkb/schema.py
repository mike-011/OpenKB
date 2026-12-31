from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# The compiled page-type subdirectories under wiki/. Shared source of truth
# for surfaces that enumerate page content (list, lint, status, skill gate).
PAGE_CONTENT_DIRS = ("summaries", "concepts", "entities")


_named: set[Path] = set()  # the search looks at every page each time


def is_inside(path: Path, root: Path) -> bool:
    """Whether the file ``path`` exists and really is in ``root``.

    A link in a knowledge base from somebody else can lead to any file of the user.
    Its text must not get into a request to the model or into the search index.
    """
    try:
        if not path.exists():
            return False
        if path.resolve().is_relative_to(root.resolve()):
            return True
    except OSError:  # a link into a folder that this user may not open
        pass
    if path not in _named:
        _named.add(path)
        logger.warning("%s is a link to a place outside %s. It is not read.", path, root)
    return False


def pages_inside(folder: Path, root: Path, pattern: str = "*.md") -> list[Path]:
    """The files of ``folder`` that match, in order, without links that lead out of ``root``."""
    return [path for path in sorted(folder.glob(pattern)) if is_inside(path, root)]


class LinkOutsideError(ValueError):
    """A page of the wiki or the folder ``raw/`` is a link to a place outside."""


class LinkedRawError(LinkOutsideError):
    """An add would put a copy into a ``raw/`` that leads out of the knowledge base."""


def refuse_linked_raw(kb_dir: Path) -> None:
    """Stop before an add puts a copy into a ``raw/`` that leads out of *kb_dir* (#1126).

    That could not be undone.
    """
    if not (kb_dir / "raw").resolve().is_relative_to(kb_dir.resolve()):
        raise LinkedRawError(
            "raw/ is a link to a place outside of the knowledge base, so no copy is put there. "
            "Nothing was added. Replace the link with a folder; to use another disk, move the whole "
            "knowledge base there. Or put the file directly into raw/ yourself, with a name "
            "without spaces, and add it there."
        )


def refuse_links_outside(wiki_dir: Path) -> None:
    """Stop before a compile when a page is a link that leads out of the wiki.

    A compile sends pages to the model, and it writes them again: that would put a
    copy with the text of the other file in place of the link. To leave such a page
    out is no way either, because its text would be replaced unread.
    """
    folders = [wiki_dir / name for name in (*PAGE_CONTENT_DIRS, "sources")]
    files = [wiki_dir / "index.md", wiki_dir / "AGENTS.md"]
    for folder in folders:
        files += sorted(folder.glob("*.md")) + sorted(folder.glob("*.json"))
    # Only a link can lead out, and to ask for that is quick with many pages.
    for path in folders + [file for file in files if file.is_symlink()]:
        if not _is_missing(path) and not is_inside(path, wiki_dir):
            raise LinkOutsideError(
                f"{path.relative_to(wiki_dir.parent)} is a link to a place outside the wiki. "
                "Nothing was sent to the model. Replace the link with a copy of what it leads "
                "to, or delete it."
            )


def _is_missing(path: Path) -> bool:
    """Whether nothing is there; a place that may not be opened is not missing."""
    try:
        return not path.exists()
    except OSError:
        return False


# Canonical empty index.md seed. Used by `openkb init` and the compiler's
# lazy-create path so they never drift.
INDEX_SEED = (
    "# Knowledge Base Index\n\n## Documents\n\n## Concepts\n\n## Entities\n\n## Explorations\n"
)

AGENTS_MD = """\
# Wiki Schema

## Directory Structure
- sources/ — Document content. Short docs as .md, long docs as .json (per-page). Do not modify directly.
- sources/images/ — Extracted images from documents, referenced by sources.
- summaries/ — One per source document. Summary of key content.
- concepts/ — Cross-document topic synthesis. Created when a theme spans multiple documents.
- entities/ — Specific named things: people, organizations, places, products, named works, events. One page per entity, accumulated across documents.
- explorations/ — Saved query results, analyses, and comparisons worth keeping.
- reports/ — Lint health check reports. Auto-generated.

## Special Files
- index.md — Content catalog: every page with link, one-line summary, organized by category.
- log.md — Chronological append-only record of operations (ingests, queries, lints).

## Page Types
- **Summary Page** (summaries/): Key content of a single source document.
- **Concept Page** (concepts/): Cross-document topic synthesis with [[wikilinks]].
- **Entity Page** (entities/): A specific named thing (proper noun) — e.g. a person, organization, place, product, named work, or event. Each page has a `type:` frontmatter field; the exact allowed type set is configurable (default: person, organization, place, product, work, event, other) and the authoritative set for this run is given in the compilation prompt. An entity differs from a concept: a concept is an abstract recurring idea; an entity is a specific named thing. Create an entity page only when the entity is central to a document or recurs across sources — do not page passing mentions.
- **Exploration Page** (explorations/): Saved query results — analyses, comparisons, syntheses.
- **Index Page** (index.md): One-liner summary of every page in the wiki. Auto-maintained.

## Index Page Format
index.md lists all documents, concepts, entities, and explorations with metadata:
- Documents: name, one-liner description, type (short|pageindex), detail access path
- Concepts: name, one-liner description
- Entities: name, type, one-liner description
- Explorations: name, one-liner description

## Log Format
Each log entry: `## [YYYY-MM-DD HH:MM:SS] operation | description`
Operations: ingest, query, lint

## Format
- Use [[wikilink]] to link other wiki pages (e.g., [[concepts/attention]])
- Standard Markdown heading hierarchy
- Keep each page focused on a single topic

## Frontmatter (managed by code — do NOT emit it in generated content)
- Every summary/concept/entity page carries a non-empty `type:` — `Summary`,
  `Concept`, or a capitalized entity subtype (e.g. `Organization`). This is the
  one field OKF requires; consumers use it for routing/filtering/presentation.
- `description:` — a single-sentence one-liner (the field formerly named `brief`).
- Do not include YAML frontmatter (---) in generated content; it is managed by code.
"""

# Backward compat alias
SCHEMA_MD = AGENTS_MD


def get_agents_md(wiki_dir: Path) -> str:
    """Return the AGENTS.md content, reading from disk if available.

    Args:
        wiki_dir: Path to the wiki directory (containing AGENTS.md).

    Returns:
        Content of wiki_dir/AGENTS.md if it exists, otherwise the hardcoded
        AGENTS_MD default.
    """
    agents_file = wiki_dir / "AGENTS.md"
    if is_inside(agents_file, wiki_dir):
        return agents_file.read_text(encoding="utf-8")
    return AGENTS_MD
