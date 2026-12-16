"""Shared constants for the openkb.config package.

Extracted to break circular imports between main.py, resolvers.py, and runtime.py.
Only DEFAULT_CONFIG and DEFAULT_ENTITY_TYPES go here — GLOBAL_CONFIG_DIR and
derived paths stay in main.py so test monkeypatches work.
"""

from __future__ import annotations

# Default configuration values. All config layering starts from this dict.
DEFAULT_CONFIG: dict = {
    "model": "gpt-5.4",
    "language": "en",
    "pageindex_threshold": 20,
    "entity_types": [
        "person",
        "organization",
        "place",
        "product",
        "work",
        "event",
    ],
    "auto_delete_added_files": False,
    "debug": False,
}

# Default entity types as a list (mutable, used as the fallback in resolve_entity_types)
DEFAULT_ENTITY_TYPES: list[str] = [
    "person",
    "organization",
    "place",
    "product",
    "work",
    "event",
]
