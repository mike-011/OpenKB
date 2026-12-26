"""The bench suite drives the real CLI, which its other tests replace (#442).

Every `openkb ...` argument list written in benchmarks/ must name a command and
options that exist, or a whole benchmark group fails on "No such option".
"""

from __future__ import annotations

import ast
from pathlib import Path

from openkb.cli import cli

BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks"


def _invocations() -> list[tuple[str, list[str]]]:
    found = []
    for path in sorted(BENCHMARKS.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.List) or not node.elts:
                continue
            words = [e.value if isinstance(e, ast.Constant) else None for e in node.elts]
            if words[0] == "openkb":
                found.append((f"{path.name}:{node.lineno}", words[1:]))
    return found


def test_the_suite_only_passes_options_the_cli_has():
    invocations = _invocations()
    assert {words[0] for _, words in invocations} >= {"init", "add", "query"}
    unknown = []
    for where, words in invocations:
        command = cli.commands.get(words[0])
        if command is None:
            unknown.append(f"{where}: no command {words[0]!r}")
            continue
        options = {o for p in command.params for o in (*p.opts, *p.secondary_opts)}
        unknown += [
            f"{where}: `openkb {words[0]}` has no option {word}"
            for word in words[1:]
            if isinstance(word, str) and word.startswith("-") and word not in options
        ]
    assert not unknown, "\n".join(unknown)
