"""Wiki page model: LLM page payloads, page reads and page writes.

Everything about an individual wiki page — parsing the LLM's page/plan JSON,
reading briefs off existing pages, and writing summary/concept/entity pages
with their frontmatter (including the ``sources:`` list edits shared with the
removal path). Extracted from ``openkb/agent/compiler.py`` (issue #225).
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path

from openkb import frontmatter
from openkb.config import DEFAULT_ENTITY_TYPES
from openkb.locks import atomic_write_text

logger = logging.getLogger(__name__)

# Default entity-type enum lives in the config layer (so config validation is
# centralized there and reusable by any command). ``_ENTITY_TYPE_LIST`` /
# ``_ENTITY_TYPES`` are the default name + validation set used when no
# config-driven set is threaded through; the EFFECTIVE set is resolved per-KB
# via ``resolve_entity_types(config)`` and substituted into the plan +
# entity-page prompts at call time inside ``_compile_concepts`` via the
# ``__ENTITY_TYPES__`` token.
_ENTITY_TYPE_LIST = DEFAULT_ENTITY_TYPES
_ENTITY_TYPES = frozenset(_ENTITY_TYPE_LIST)


def _parse_json(text: str) -> list | dict:
    """Parse JSON from LLM response, handling fences, prose, and malformed JSON."""
    from json_repair import repair_json

    cleaned = text.strip()
    if cleaned.startswith("```"):
        first_nl = cleaned.find("\n")
        cleaned = cleaned[first_nl + 1 :] if first_nl != -1 else cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
    result = json.loads(repair_json(cleaned.strip()))
    if not isinstance(result, (dict, list)):
        raise ValueError(f"Expected JSON object or array, got {type(result).__name__}")
    return result


def _parse_page_json(text: str) -> dict | None:
    """Parse an LLM page response into a single JSON object.

    Unwraps a single-element ``[{...}]`` array (some models wrap the object in
    a list). Returns ``None`` when the response is valid JSON of the wrong
    shape (empty/multi-element array, list of scalars) so callers skip the page
    rather than persisting the raw JSON text as its body. Propagates the
    json/ValueError from ``_parse_json`` when the text isn't JSON at all, which
    callers catch to fall back to treating ``raw`` as a prose-markdown body.
    """
    parsed = _parse_json(text)
    if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
        parsed = parsed[0]
    return parsed if isinstance(parsed, dict) else None


def _page_fields(raw: str) -> tuple[str, str, dict | None]:
    """Map a page LLM response to ``(brief, content, obj)``.

    - JSON object (or a single-element ``[{...}]`` array): brief/content come
      from it and ``obj`` is the dict (entity callers read ``type`` from it).
    - Valid JSON of the wrong shape (multi/empty array, scalar): ``("", "",
      None)`` — the empty content makes ``_require_nonempty_content`` skip the
      page rather than persisting the raw JSON text as its body.
    - Not JSON at all: ``("", raw, None)`` — ``raw`` is written as a
      prose-markdown body (the legitimate fallback for models that emit
      markdown instead of JSON).

    Shared by all four page-generation closures so a new edge case is handled
    in one place instead of four near-identical blocks.
    """
    try:
        obj = _parse_page_json(raw)
    except (json.JSONDecodeError, ValueError):
        return "", raw, None
    if obj is None:
        return "", "", None
    return obj.get("description", ""), (obj.get("content") or ""), obj


def _filter_concept_items(items: list, label: str) -> list[dict]:
    """Keep only dicts that carry a non-empty ``name``; warn about anything else."""
    if not isinstance(items, list):
        logger.warning(
            "concepts plan: %s was %s, expected list — dropping", label, type(items).__name__
        )
        return []
    valid = [
        c
        for c in items
        if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"].strip()
    ]
    if len(valid) < len(items):
        reasons: list[str] = []
        for c in items:
            if not isinstance(c, dict):
                reasons.append(type(c).__name__)
            elif not isinstance(c.get("name"), str) or not c["name"].strip():
                reasons.append("dict-missing-name")
        logger.warning(
            "concepts plan: dropped %d malformed %s item(s) (reasons: %s)",
            len(items) - len(valid),
            label,
            ", ".join(sorted(set(reasons))),
        )
    return valid


def _require_nonempty_content(content, name: str) -> None:
    """Raise if a concept body is missing or whitespace-only."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError(f"LLM returned empty content for concept {name!r}")


def _filter_related_slugs(items: list) -> list[str]:
    """Keep only non-empty string slugs; warn about anything else."""
    if not isinstance(items, list):
        logger.warning(
            "concepts plan: related was %s, expected list — dropping", type(items).__name__
        )
        return []
    valid = [s for s in items if isinstance(s, str) and s.strip()]
    if len(valid) < len(items):
        bad_types = sorted(
            {type(s).__name__ for s in items if not (isinstance(s, str) and s.strip())}
        )
        logger.warning(
            "concepts plan: dropped %d malformed related item(s) (types: %s)",
            len(items) - len(valid),
            ", ".join(bad_types),
        )
    return valid


def _filter_entity_items(items: object, valid_types: frozenset | None = None) -> list[dict]:
    """Validate entity create/update objects: require name+title, coerce type.

    Each kept item is normalized to ``{"name", "title", "type"}`` where
    ``type`` falls back to ``"other"`` when missing or outside ``valid_types``
    and ``title`` falls back to ``name``. ``valid_types`` defaults to the
    module-level ``_ENTITY_TYPES`` so callers that don't thread a config-driven
    set keep today's behavior.
    """
    if valid_types is None:
        valid_types = _ENTITY_TYPES
    out: list[dict] = []
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        title = it.get("title") if isinstance(it.get("title"), str) else name
        etype = it.get("type")
        if not isinstance(etype, str) or etype not in valid_types:
            etype = "other"
        out.append({"name": name, "title": title, "type": etype})
    return out


def _parse_entities_plan(parsed: object, valid_types: frozenset | None = None) -> dict:
    """Extract the entities group from a plan dict, with graceful fallback.

    Returns ``{"create": [...], "update": [...], "related": [...]}``. A
    missing/malformed ``entities`` key yields empty lists, so older or
    partial LLM responses never raise.
    """
    empty = {"create": [], "update": [], "related": []}
    if not isinstance(parsed, dict):
        return empty
    group = parsed.get("entities")
    if not isinstance(group, dict):
        return empty
    return {
        "create": _filter_entity_items(group.get("create", []), valid_types),
        "update": _filter_entity_items(group.get("update", []), valid_types),
        "related": _filter_related_slugs(group.get("related", [])),
    }


def _read_wiki_context(wiki_dir: Path) -> tuple[str, list[str]]:
    """Read current index.md content and list of existing concept slugs."""
    index_path = wiki_dir / "index.md"
    index_content = index_path.read_text(encoding="utf-8") if index_path.exists() else ""

    concepts_dir = wiki_dir / "concepts"
    existing = sorted(p.stem for p in concepts_dir.glob("*.md")) if concepts_dir.exists() else []

    return index_content, existing


def _resolve_description(fm: dict) -> str:
    """Return a non-empty description string from a frontmatter dict.

    Checks ``description`` first, then the legacy ``brief`` key. Returns
    an empty string when neither key holds a non-blank string value.
    """
    for key in ("description", "brief"):
        v = fm.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _read_concept_briefs(wiki_dir: Path) -> str:
    """Read existing concept pages and return compact one-line summaries.

    For each concept, reads the ``description:`` field (falling back to legacy
    ``brief:``) from YAML frontmatter if present; otherwise falls back to
    truncating the first 150 chars of the body (newlines collapsed to spaces).
    Formats each as ``- {slug}: {description}``.

    Returns "(none yet)" if the concepts directory is missing or empty.
    """
    concepts_dir = wiki_dir / "concepts"
    if not concepts_dir.exists():
        return "(none yet)"

    md_files = sorted(concepts_dir.glob("*.md"))
    if not md_files:
        return "(none yet)"

    lines: list[str] = []
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        fm_dict = frontmatter.parse(text)
        brief = _resolve_description(fm_dict)
        if not brief:
            parts = frontmatter.split(text)
            body = parts[1] if parts is not None else text
            brief = body.strip().replace("\n", " ")[:150]
        if brief:
            lines.append(f"- {path.stem}: {brief}")

    return "\n".join(lines) or "(none yet)"


def _read_entity_briefs(wiki_dir: Path) -> str:
    """Read existing entity pages as compact lines for the plan call.

    Formats each as ``- {slug} ({type}, {n} sources) — {brief}``. The source
    count is the cross-document recurrence signal the LLM uses to decide
    create-vs-update and salience. Returns "(none yet)" when empty.
    """
    entities_dir = wiki_dir / "entities"
    if not entities_dir.exists():
        return "(none yet)"

    md_files = sorted(entities_dir.glob("*.md"))
    if not md_files:
        return "(none yet)"

    lines: list[str] = []
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        fm_dict = frontmatter.parse(text)
        brief = _resolve_description(fm_dict)
        etype = str(fm_dict.get("type") or "").strip().lower() or "other"
        n_sources = len(fm_dict["sources"]) if isinstance(fm_dict.get("sources"), list) else 0
        if not brief:
            parts = frontmatter.split(text)
            body = parts[1] if parts is not None else text
            brief = body.strip().replace("\n", " ")[:150]
        suffix = f" — {brief}" if brief else ""
        lines.append(f"- {path.stem} ({etype}, {n_sources} sources){suffix}")

    return "\n".join(lines) or "(none yet)"


def _write_summary(
    wiki_dir: Path, doc_name: str, summary: str, doc_type: str = "short", description: str = ""
) -> None:
    """Write summary page with frontmatter."""
    parts = frontmatter.split(summary)
    if parts is not None:
        _, summary = parts
        summary = summary.lstrip("\n")
    summaries_dir = wiki_dir / "summaries"
    summaries_dir.mkdir(parents=True, exist_ok=True)
    ext = "md" if doc_type == "short" else "json"
    fm_lines = [_yaml_kv_line("type", "Summary")]
    if description:
        fm_lines.append(_yaml_kv_line("description", description))
    fm_lines.append(f"doc_type: {doc_type}")
    fm_lines.append(_yaml_kv_line("full_text", f"sources/{doc_name}.{ext}"))
    fm_block = "---\n" + "\n".join(fm_lines) + "\n---\n\n"
    atomic_write_text(summaries_dir / f"{doc_name}.md", fm_block + summary)


_SAFE_NAME_RE = re.compile(r"[^\w\-]")


def _sanitize_concept_name(name: str) -> str:
    """Sanitize a concept name for safe use as a filename."""
    name = unicodedata.normalize("NFKC", name)
    sanitized = _SAFE_NAME_RE.sub("-", name).strip("-")
    return sanitized or "unnamed-concept"


_yaml_kv_line = frontmatter.kv_line
_yaml_list_line = frontmatter.list_line
_parse_yaml_list_value = frontmatter.parse_list_value


def _write_concept(
    wiki_dir: Path, name: str, content: str, source_file: str, is_update: bool, brief: str = ""
) -> None:
    """Write or update a concept page, managing the sources frontmatter."""
    concepts_dir = wiki_dir / "concepts"
    concepts_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_concept_name(name)
    path = (concepts_dir / f"{safe_name}.md").resolve()
    if not path.is_relative_to(concepts_dir.resolve()):
        logger.warning("Concept name escapes concepts dir: %s", name)
        return

    if is_update and path.exists():
        existing = path.read_text(encoding="utf-8")
        if source_file not in existing:
            existing = _prepend_source_to_frontmatter(existing, source_file)
        # Strip frontmatter from LLM content to avoid duplicate blocks
        clean_parts = frontmatter.split(content)
        clean = clean_parts[1].lstrip("\n") if clean_parts is not None else content
        # Replace body with LLM rewrite (prompt asks for full rewrite, not delta)
        ex_parts = frontmatter.split(existing)
        if ex_parts is not None:
            fm_block, _ = ex_parts
            existing = fm_block + "\n" + clean
        else:
            # Malformed/absent frontmatter (opening ``---`` with no closing
            # delimiter, or no frontmatter at all): rebuild valid frontmatter
            # rather than writing a bare body. Recover any sources already
            # listed in the broken block first.
            recovered: list[str] = []
            for ln in existing.split("\n"):
                if ln.lstrip().startswith("sources:"):
                    parsed = _parse_yaml_list_value(ln)
                    if parsed:
                        recovered = parsed
                    break
            merged = [source_file] + [s for s in recovered if s != source_file]
            fm_lines = [
                _yaml_kv_line("type", "Concept"),
                _yaml_list_line("sources", merged),
            ]
            if brief:
                fm_lines.append(_yaml_kv_line("description", brief))
            existing = frontmatter.block(fm_lines) + clean
            atomic_write_text(path, existing)
            return
        # Guarantee type + refresh description on update; remove legacy brief:.
        ex_parts2 = frontmatter.split(existing)
        if ex_parts2 is not None:
            fm_block, body = ex_parts2
            fm_block = _set_fm_line(fm_block, "type", "Concept")
            if brief:
                fm_block = _set_fm_line(fm_block, "description", brief)
            # Drop legacy brief: lines (migrated to description:).
            fm_block = frontmatter.drop_line(fm_block, "brief")
            existing = fm_block + body
        atomic_write_text(path, existing)
    else:
        clean_parts = frontmatter.split(content)
        if clean_parts is not None:
            content = clean_parts[1].lstrip("\n")
        fm_lines = [
            _yaml_kv_line("type", "Concept"),
            _yaml_list_line("sources", [source_file]),
        ]
        if brief:
            fm_lines.append(_yaml_kv_line("description", brief))
        fm_block = "---\n" + "\n".join(fm_lines) + "\n---\n\n"
        atomic_write_text(path, fm_block + content)


def _write_entity(
    wiki_dir: Path,
    name: str,
    content: str,
    source_file: str,
    is_update: bool,
    brief: str = "",
    type_: str = "other",
    aliases: list[str] | None = None,
) -> None:
    """Write or update an entity page in entities/, managing frontmatter.

    Frontmatter fields: ``sources`` (list), ``type`` (one of the entity
    enum, capitalized on write), ``description`` (one-liner), and optional
    ``aliases`` (list, omitted when empty). On update the new source is
    prepended and the body replaced with the LLM rewrite; ``type`` is
    preserved from the new write.
    """
    entities_dir = wiki_dir / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_concept_name(name)
    path = (entities_dir / f"{safe_name}.md").resolve()
    if not path.is_relative_to(entities_dir.resolve()):
        logger.warning("Entity name escapes entities dir: %s", name)
        return

    # Strip any frontmatter the LLM body may carry.
    clean_parts = frontmatter.split(content)
    clean = clean_parts[1].lstrip("\n") if clean_parts is not None else content

    def _build_entity_frontmatter(sources: list[str]) -> str:
        fm_lines = [_yaml_list_line("sources", sources)]
        fm_lines.append(_yaml_kv_line("type", (type_ or "other").title()))
        if brief:
            fm_lines.append(_yaml_kv_line("description", brief))
        if aliases:
            fm_lines.append(_yaml_list_line("aliases", aliases))
        return "---\n" + "\n".join(fm_lines) + "\n---\n\n"

    if is_update and path.exists():
        existing = path.read_text(encoding="utf-8")
        if source_file not in existing:
            existing = _prepend_source_to_frontmatter(existing, source_file)
        ex_parts = frontmatter.split(existing)
        if ex_parts is not None:
            fm_block, _ = ex_parts
            fm_block = _set_fm_line(fm_block, "description", brief) if brief else fm_block
            fm_block = _set_fm_line(fm_block, "type", type_.title()) if type_ else fm_block
            # Drop any legacy ``brief:`` key (migrated to ``description:``),
            # mirroring _write_concept's update path.
            fm_block = frontmatter.drop_line(fm_block, "brief")
            existing = fm_block + "\n" + clean
        else:
            # Malformed/absent frontmatter (opening ``---`` with no closing
            # delimiter, or no frontmatter at all): rebuild valid frontmatter
            # rather than writing a body-only page. Recover any sources already
            # listed in the broken block first — otherwise a multi-source
            # entity would be truncated to just this document.
            recovered: list[str] = []
            for ln in existing.split("\n"):
                if ln.lstrip().startswith("sources:"):
                    parsed = _parse_yaml_list_value(ln)
                    if parsed:
                        recovered = parsed
                    break
            merged = [source_file] + [s for s in recovered if s != source_file]
            existing = _build_entity_frontmatter(merged) + clean
        atomic_write_text(path, existing)
        return

    atomic_write_text(path, _build_entity_frontmatter([source_file]) + clean)


_set_fm_line = frontmatter.set_line


def _prepend_source_to_frontmatter(text: str, source_file: str) -> str:
    """Prepend ``source_file`` to the inline ``sources:`` list in YAML frontmatter.

    Creates the frontmatter or the ``sources:`` line if missing. Returns the
    text unchanged if ``source_file`` is already present in the list, or if
    the frontmatter is malformed (no closing ``---``).
    """
    if not text.startswith("---"):
        return f"---\n{_yaml_list_line('sources', [source_file])}\n---\n\n" + text

    parts = frontmatter.split(text)
    if parts is None:
        return text

    fm_block, body = parts
    # Strip the trailing closing delimiter to get the prefix lines (opening
    # "---" + content lines), then re-append it. `frontmatter.split` leaves the
    # closing at the end of fm_block as either "\n---\n" or a bare "\n---" (when
    # the page ends at the delimiter with no trailing newline). Assuming only
    # "\n---\n" would, for the bare form, make the strip below collapse the
    # whole block and drop every existing frontmatter key.
    closing = "\n---\n" if fm_block.endswith("\n---\n") else "\n---"
    fm_prefix = fm_block[: -len(closing)]
    fm_lines = fm_prefix.split("\n")

    for i, line in enumerate(fm_lines):
        if not line.lstrip().startswith("sources:"):
            continue
        items = _parse_yaml_list_value(line)
        if items is None:
            return text
        if source_file in items:
            return text
        items.insert(0, source_file)
        fm_lines[i] = _yaml_list_line("sources", items)
        return "\n".join(fm_lines) + closing + body

    fm_lines.insert(1, _yaml_list_line("sources", [source_file]))
    return "\n".join(fm_lines) + closing + body


def _remove_source_from_frontmatter(text: str, source_file: str) -> tuple[str, bool]:
    """Remove ``source_file`` from the inline ``sources:`` list in YAML frontmatter.

    Returns ``(rewritten_text, sources_now_empty)``. ``sources_now_empty`` is
    True when ``source_file`` was the only remaining item in the list (callers
    can use this to decide whether to delete the page entirely).

    If the frontmatter is missing, malformed, has no ``sources:`` line, or
    the source is not present in the list, returns ``(text, False)``.
    """
    if not text.startswith("---"):
        return text, False

    parts = frontmatter.split(text)
    if parts is None:
        return text, False

    fm_block, body = parts
    # See _prepend_source_to_frontmatter: the closing delimiter may be "\n---\n"
    # or a bare "\n---" (no trailing newline); strip whichever is present so the
    # existing frontmatter lines (and the sources: line we need) are preserved.
    closing = "\n---\n" if fm_block.endswith("\n---\n") else "\n---"
    fm_prefix = fm_block[: -len(closing)]
    fm_lines = fm_prefix.split("\n")

    for i, line in enumerate(fm_lines):
        if not line.lstrip().startswith("sources:"):
            continue
        items = _parse_yaml_list_value(line)
        if items is None:
            return text, False
        if source_file not in items:
            return text, False
        items.remove(source_file)
        fm_lines[i] = _yaml_list_line("sources", items)
        return "\n".join(fm_lines) + closing + body, len(items) == 0

    return text, False


def _format_known_targets(targets: set[str]) -> str:
    """Format the whitelist as a bulleted Markdown list for prompt injection."""
    if not targets:
        return "(none yet — do not use any [[wikilinks]] in your output)"
    return "\n".join(f"- {t}" for t in sorted(targets))
