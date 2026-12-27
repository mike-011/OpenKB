"""Which wiki pages count for the retention score (#773).

A fact is retained when it is on a page that the model wrote. ``wiki/sources/``
is a copy of the input made without the model, ``wiki/log.md`` lists file names,
and ``wiki/index.md`` only points to pages: none of them says anything about the
model.

Runs made before #773 counted those files too. Their ``results.json`` lists where
each fact was found, so ``benchmarks/recount.py`` counts the score again.
"""

from __future__ import annotations

from pathlib import Path

# Folders of ``wiki/`` whose pages are written by the model during ``openkb add``.
MODEL_PAGE_FOLDERS = ("summaries", "concepts", "entities")


def is_model_page(name: str) -> bool:
    """Whether *name*, a path relative to the knowledge base, is a page of the model."""
    parts = Path(name).parts
    return len(parts) > 2 and parts[0] == "wiki" and parts[1] in MODEL_PAGE_FOLDERS


def model_pages(kb: Path) -> list[tuple[str, str]]:
    """``(relative path, text)`` of every page the model wrote in *kb*."""
    pages = ((p.relative_to(kb).as_posix(), p) for p in sorted((kb / "wiki").rglob("*.md")))
    return [(name, p.read_text(encoding="utf-8")) for name, p in pages if is_model_page(name)]
