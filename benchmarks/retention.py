"""Which wiki pages count for the retention score, and a recount of stored runs (#773).

A fact is retained when it is on a page that the model wrote. ``wiki/sources/``
is a copy of the input made without the model, ``wiki/log.md`` lists file names,
and ``wiki/index.md`` only points to pages: none of them says anything about the
model.

Runs made before #773 counted those files too. Their ``results.json`` lists where
each fact was found, so the score can be counted again without the model:

    python benchmarks/retention.py docs/local-llm
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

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


def recount(results: dict[str, Any]) -> tuple[int, list[str]] | None:
    """Score and lost facts of a stored run by the present rule.

    ``lost`` holds the facts that were stored as retained but are on no page of
    the model. ``None``: the run has no retention group. Reads a single pass
    (``found_in`` on the fact) and a repeated run (``found_in`` in every pass).
    """
    group = results["groups"].get("context_recall")
    if group is None:
        return None
    score, lost = 0, []
    for fact in group["facts"]:
        if all(any(map(is_model_page, run["found_in"])) for run in fact.get("runs", [fact])):
            score += 1
        elif fact["retained"]:
            lost.append(fact["id"])
    return score, lost


def main(argv: list[str] | None = None) -> None:
    folders = sys.argv[1:] if argv is None else argv
    print("| Run | Stored | Recounted | Facts on no page of the model |")
    print("|---|---|---|---|")
    for path in sorted(p for folder in folders for p in Path(folder).rglob("results.json")):
        results = json.loads(path.read_text(encoding="utf-8"))
        counted = recount(results) if "groups" in results else None
        if counted is None:
            continue
        stored = results["groups"]["context_recall"]
        total = stored["total"]
        lost = ", ".join(counted[1]) or "-"
        print(f"| {results['label']} | {stored['score']}/{total} | {counted[0]}/{total} | {lost} |")


if __name__ == "__main__":
    main()
