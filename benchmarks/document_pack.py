"""Loader for the invented multilingual documents in ``benchmarks/pack``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

PACK_DIR = Path(__file__).resolve().parent / "pack"
CORE = "core"


def load_pack() -> dict[str, dict[str, Any]]:
    """Return ``{"core": ..., "<language code>": ...}``, core first."""
    codes = sorted((p.stem for p in PACK_DIR.glob("*.yaml")), key=lambda code: (code != CORE, code))
    return {
        code: yaml.safe_load((PACK_DIR / f"{code}.yaml").read_text(encoding="utf-8"))
        for code in codes
    }


def write_documents(pack: dict[str, dict[str, Any]], target: Path) -> list[Path]:
    """Write every document of *pack* as Markdown into *target*."""
    target.mkdir(parents=True, exist_ok=True)
    written = []
    for part in pack.values():
        for name, text in part["documents"].items():
            path = target / f"{name}.md"
            path.write_text(text, encoding="utf-8")
            written.append(path)
    return written
