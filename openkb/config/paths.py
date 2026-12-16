"""Shared filesystem paths for openkb.config.

Kept separate so test fixtures can monkeypatch GLOBAL_CONFIG_DIR and have it
affect all internal users (main.py, resolvers.py, etc.) without circular imports.
"""

from __future__ import annotations

from pathlib import Path

# Global config directory: ~/.config/openkb
# Defined as a module-level variable so test fixtures can monkeypatch it.
GLOBAL_CONFIG_DIR = Path.home() / ".config" / "openkb"
GLOBAL_CONFIG_PATH = GLOBAL_CONFIG_DIR / "global.yaml"
GLOBAL_CONFIG_LOCK_PATH = GLOBAL_CONFIG_DIR / "global.lock"
