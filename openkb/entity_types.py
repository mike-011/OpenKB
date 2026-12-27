"""Entity-type vocabulary and its resolution from the ``entity_types:`` config key."""

from __future__ import annotations

import logging
import re
import unicodedata

logger = logging.getLogger("openkb.config")

# Default entity-type vocabulary. Overridable globally / per-KB via the optional
# ``entity_types:`` config key (see ``resolve_entity_types``).
DEFAULT_ENTITY_TYPES: tuple[str, ...] = (
    "person",
    "organization",
    "place",
    "product",
    "work",
    "event",
    "other",
)


def clean_entity_type(raw: str) -> str:
    """Lower-case ``raw`` and keep letters of every alphabet, digits, spaces,
    ``_``, ``-`` and the apostrophe (a part of Ukrainian
    words). The apostrophe has several signs; all become ``'``, so that a type is
    the same for the settings and for the model, whichever sign was typed."""
    text = re.sub("[\u2018\u2019\u02bc`]", "'", unicodedata.normalize("NFC", raw).lower())
    # Vowel signs of Indic scripts are marks (M), not letters.
    kept = (c for c in text if c.isalnum() or c in " _-'" or unicodedata.category(c)[0] == "M")
    return "".join(kept).strip(" '")


def entity_type_title(type_: str) -> str:
    """``type_`` as written in the page header: every word capitalized."""
    return re.sub(r"(?<=')\w", lambda m: m[0].lower(), type_.title())


def resolve_entity_types(config: dict, *, warn: bool = True) -> list[str]:
    """Resolve the effective entity-type list from a loaded config dict.

    If ``config["entity_types"]`` is a non-empty list, each string item is
    cleaned (lowercased, trimmed, restricted by :func:`clean_entity_type` so a stray
    brace/punctuation can't leak into a prompt template or frontmatter value);
    non-string items (YAML nulls, numbers) are skipped. The cleaned list is
    de-duped (order preserving) and ``"other"`` is always appended when missing
    (it is the coercion fallback). Otherwise — key absent, not a list, empty,
    or fully malformed — :data:`DEFAULT_ENTITY_TYPES` is returned, so behavior
    is byte-identical to the default.

    ``warn`` logs a warning when ``entity_types`` is present-but-malformed. It is
    ``True`` for the compile path (a real config problem the author should see)
    and passed ``False`` by the config-READ endpoints, which run on every GET and
    must not spam the log for a malformed value.
    """
    raw = config.get("entity_types")
    if raw is None:
        return list(DEFAULT_ENTITY_TYPES)
    if not isinstance(raw, list):
        if warn:
            logger.warning(
                "config: 'entity_types' must be a list of strings, got %s — "
                "falling back to the default entity types.",
                type(raw).__name__,
            )
        return list(DEFAULT_ENTITY_TYPES)
    cleaned: list[str] = []
    for x in raw:
        if not isinstance(x, str):
            continue  # skip YAML nulls/numbers (str(None) would become "none")
        s = clean_entity_type(x)
        if s and s not in cleaned:
            cleaned.append(s)
    if not cleaned:
        if warn:
            logger.warning(
                "config: 'entity_types' was present but yielded no usable values — "
                "falling back to the default entity types.",
            )
        return list(DEFAULT_ENTITY_TYPES)
    if "other" not in cleaned:
        cleaned.append("other")
    return cleaned
