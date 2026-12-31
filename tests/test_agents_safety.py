"""Safety of the files the agents read and run (AGENTS/, #1177).

`AGENTS/rules/*.md` are orders an agent follows, and `AGENTS/scripts/*.py` are
scripts it runs with its own rights. So: no hidden text that gives orders, and
the scripts cannot change or delete a file of the project — everything they
change goes through `gh`.

Runs in the workflow `agents-safety`, which starts when `AGENTS/` changes; the
full test suite runs it as well.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_AGENTS = _ROOT / "AGENTS"
_DOCUMENTS = sorted([_ROOT / "AGENTS.md", *(_AGENTS / "rules").glob("*.md")])
_SCRIPTS = sorted((_AGENTS / "scripts").glob("*.py"))


def _risky_lines():
    path = _ROOT / "scripts" / "risky_lines.py"
    spec = importlib.util.spec_from_file_location("risky_lines_of_agents_safety", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RISKS = _risky_lines().RISKS
_ORDERS = _RISKS["may give orders to an agent"]
_UNREADABLE = _RISKS["nobody can read it"]

# What an agent script may start: the `gh` CLI, and git only to read.
_SAFE_GIT = {
    "fetch",
    "rev-parse",
    "merge-base",
    "merge-tree",
    "diff",
    "log",
    "show",
    "status",
    "ls-files",
}
_FORBIDDEN_GIT = {"push", "reset", "checkout", "clean", "apply", "commit", "rebase", "rm"}
_RUNNERS = {"run", "Popen", "call", "check_call", "check_output"}

# A call that would change or delete a file of the working tree.
_WRITE_CALLS = {
    "open",
    "write_text",
    "write_bytes",
    "unlink",
    "rmdir",
    "remove",
    "removedirs",
    "mkdir",
    "makedirs",
    "rename",
    "replace",
    "rmtree",
    "move",
    "copy",
    "copy2",
    "copyfile",
    "system",
    "popen",
    "spawn",
}
_NETWORK = {"urllib", "http", "socket", "requests", "httpx", "aiohttp", "ftplib", "smtplib"}


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _called_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _subprocess_calls(tree: ast.Module) -> list[ast.Call]:
    """``subprocess.run`` and its brothers, and them only."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
        and node.func.attr in _RUNNERS
    ]


def _first_word(node: ast.Call) -> str | None:
    """The program of a ``subprocess.run([...])`` call when the list is a literal."""
    args = node.args
    if not args or not isinstance(args[0], ast.List) or not args[0].elts:
        return None
    first = args[0].elts[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def _git_calls(tree: ast.Module) -> list[str]:
    """The git subcommands the code names, e.g. ``git("fetch", ...)``."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _called_name(node) == "git" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.append(first.value)
    return found


@pytest.mark.parametrize("path", _DOCUMENTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_no_rule_gives_hidden_orders(path):
    """A document an agent follows may not hold a hidden instruction or a blob."""
    text = path.read_text(encoding="utf-8")
    assert not _ORDERS.search(text), _ORDERS.search(text).group(0)
    assert not _UNREADABLE.search(text), _UNREADABLE.search(text).group(0)


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_no_script_holds_hidden_orders(path):
    """The same for the scripts: no hidden order and no blob nobody can read."""
    text = path.read_text(encoding="utf-8")
    assert not _ORDERS.search(text), _ORDERS.search(text).group(0)
    assert not _UNREADABLE.search(text), _UNREADABLE.search(text).group(0)


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_a_script_changes_no_file_of_the_project(path):
    """The scripts change GitHub objects only; a file on disk they never write or delete."""
    bad = [
        f"{node.lineno}: {name}()"
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call) and (name := _called_name(node)) in _WRITE_CALLS
    ]
    assert not bad, f"write through gh only; found on disk: {bad}"


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_a_script_starts_only_gh_or_git(path):
    """A process is started as a list (no shell), and the program is `gh` or `git`."""
    bad = []
    for node in _subprocess_calls(_tree(path)):
        shell = next((kw.value for kw in node.keywords if kw.arg == "shell"), None)
        if shell is not None and not (isinstance(shell, ast.Constant) and shell.value is False):
            bad.append(f"{node.lineno}: shell={ast.dump(shell)}")
        word = _first_word(node)
        if word not in {"gh", "git"}:
            bad.append(f"{node.lineno}: program {word!r}")
    assert not bad, f"only gh or git, as a list without a shell: {bad}"


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_a_script_runs_no_git_that_changes_the_tree(path):
    """git is there to read: fetch, rev-parse, merge-base, merge-tree and friends."""
    for sub in _git_calls(_tree(path)):
        assert sub not in _FORBIDDEN_GIT, f"{sub} changes the tree"
        assert sub in _SAFE_GIT, f"new git subcommand {sub!r}: say why it is safe"


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_a_script_has_no_network_and_no_keys(path):
    """No HTTP module and no token of the environment: GitHub is reached by `gh` only."""
    tree = _tree(path)
    modules = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not (modules & _NETWORK), f"network module: {sorted(modules & _NETWORK)}"
    source = path.read_text(encoding="utf-8")
    assert "os.environ" not in source and "os.getenv" not in source, "a token from the environment"
