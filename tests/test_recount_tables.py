"""The two recount tables of ``docs/local-llm/README.md`` agree with the stored runs (#945).

``python -m benchmarks.recount docs/local-llm`` gives their numbers. A wrong one
("9 → **7**" for "9 → **8**") passed before. The leaderboard above them has its own
test in ``test_leaderboard.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from benchmarks.recount import recount

FOLDER = Path(__file__).parents[1] / "docs" / "local-llm"
README = (FOLDER / "README.md").read_text(encoding="utf-8")


def _runs() -> dict[str, dict[str, dict]]:
    """Name of the model → what a recount of its stored run gives."""
    runs = {}
    for path in sorted(FOLDER.rglob("results.json")):
        results = json.loads(path.read_text(encoding="utf-8"))
        if "groups" in results:
            runs[re.sub(r"-(req)?ctx\d+$", "", results["label"])] = recount(results)
    return runs


RUNS = _runs()


def _table(text: str, header: str) -> dict[str, list[str]]:
    """First cell → the other cells, for the table whose header line begins with *header*."""
    lines = text.splitlines()
    (start,) = (n for n, line in enumerate(lines) if line.startswith(header))
    rows: dict[str, list[str]] = {}
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        name, *cells = (cell.strip() for cell in line.strip("|").split("|"))
        assert name not in rows, f"two rows for {name}"
        rows[name] = cells
    return rows


def _change(row: dict) -> str:
    stored, now = row["stored"], row["now"]
    return str(now) if stored == now else f"{stored} → **{now}**"


def _differences(text: str) -> list[str]:
    """Every row of the two tables that does not say what the recount gives."""
    expected: dict[str, dict[str, list[str]]] = {"recount": {}, "lost facts": {}}
    for name, run in RUNS.items():
        numbers = [_change(run[group]) for group in ("tools", "pipeline", "context_recall")]
        expected["recount"][name] = [*numbers, str(len(run["pipeline"]["kept"]))]
        expected["lost facts"][name] = [", ".join(run["context_recall"]["lost"]) or "-"]
    written = {
        "recount": _table(text, "| Model | Tools (14) | Pipeline (26) |"),
        "lost facts": _table(text, "| Model | Facts on no page"),
    }
    found = []
    for table, rows in expected.items():
        for name in sorted(rows.keys() | written[table].keys()):
            says, gives = written[table].get(name), rows.get(name)
            # A run that a recount does not change needs no row.
            unchanged = all(row["stored"] == row["now"] for row in RUNS.get(name, {}).values())
            if says != gives and not (says is None and unchanged):
                found.append(f"{table}, {name}: README {says}, stored run {gives}")
    return found


def test_the_tables_say_what_the_recount_gives():
    assert len(RUNS) >= 6
    assert _differences(README) == []


@pytest.mark.parametrize(
    ("table", "right", "wrong"),
    [
        ("recount", "| qwen3.5-9b | 13 | 7 → **6** |", "| qwen3.5-9b | 13 | 7 → **5** |"),
        ("recount", "| 20 → **19** | 9 | 13 |", "| 20 → **19** | 9 | 12 |"),
        ("recount", "| gemma4-12b | 13 → **12** | 9 | 9 → **7** | 3 |\n", ""),
        ("recount", "| qwen3-14b | 13 | 22 | 9 | 5 |", "| qwen3-15b | 13 | 22 | 9 | 5 |"),
        ("lost facts", "| backup-2-gen, pl-konserwacja-sat-0300 |", "| backup-2-gen |"),
        ("lost facts", "| qwen3-14b | - |", "| qwen3-14b | disk-15 |"),
    ],
)
def test_a_wrong_row_is_found(table, right, wrong):
    assert README.count(right) == 1
    (found,) = _differences(README.replace(right, wrong))
    assert found.startswith(table)
