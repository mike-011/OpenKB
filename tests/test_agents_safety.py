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
    "rev-list",
    "cat-file",
}
_FORBIDDEN_GIT = {"push", "reset", "checkout", "clean", "apply", "commit", "rebase", "rm"}
# The only exceptions: this script may do this one thing, and why. An entry that
# is no longer needed fails, so the list cannot grow old.
_ALLOWED = {
    ("merges.py", "write_text()"): "a settings file for git, in a temporary folder",
    ("merges.py", "git *args in git()"): "the helper that passes on; each caller is checked",
    ("merges.py", "git *command in merge()"): "merge-tree with its options, which writes no file",
    ("merges.py", "git commit-tree"): "makes a commit that is on no branch",
    ("integrate.py", "program SUITE in main()"): "the test suite of the project, only with --test",
    ("integrate.py", "git worktree"): "the trial batch gets a folder of its own",
    ("integrate.py", "git checkout"): "only in that folder, after a check that nothing gets lost",
    ("integrate.py", "git branch"): "only lists branches",
    ("integrate.py", "os.environ"): "read to take the keys out, before the tests start",
    ("update_branches.py", "git push"): "own pull requests, only with --push",
    ("work.py", "git *args in git()"): "the helper that starts git; each caller is checked",
}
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


def _words(node: ast.Call) -> list[ast.expr]:
    """The command of a ``subprocess.run([...])`` call: its words, or the one variable."""
    first = node.args[0] if node.args else ast.Constant(None)
    return first.elts if isinstance(first, ast.List) and first.elts else [first]


def _text(word: ast.expr) -> str:
    """A fixed word as it is, and anything else as it stands in the code."""
    fixed = isinstance(word, ast.Constant) and isinstance(word.value, str)
    return word.value if fixed else ast.unparse(word)


def _places(tree: ast.Module) -> dict[ast.AST, str]:
    """The function that each node stands in, the innermost one."""
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    return {node: f" in {f.name}()" for f in functions for node in ast.walk(f)}


def _git_calls(tree: ast.Module) -> list[tuple[str, list[ast.expr]]]:
    """Subcommand and words, of ``git("fetch", ...)`` and ``subprocess.run(["git", ...])``."""
    calls = [
        (node, node.args)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _called_name(node) == "git"
    ]
    for node in _subprocess_calls(tree):
        program, *words = _words(node)
        if _text(program) == "git":
            calls.append((node, words))
    places = _places(tree)
    return [(_subcommand(words, places.get(node, "")), words) for node, words in calls]


def _subcommand(words: list[ast.expr], place: str) -> str:
    """The first fixed word that is no option; without one, the list passed on, and where."""
    skip = False
    for word in words:
        if skip or not isinstance(word, ast.Constant):
            skip = False
        elif _text(word) in {"-C", "-c"}:
            skip = True
        elif not _text(word).startswith("-"):
            return _text(word)
    passed_on = [word for word in words if isinstance(word, ast.Starred)]
    return _text((passed_on or words)[0]) + place if words else ""


def _written(tree: ast.Module) -> list[tuple[int, str]]:
    return [
        (node.lineno, f"{name}()")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (name := _called_name(node)) in _WRITE_CALLS
    ]


def _programs(tree: ast.Module) -> list[tuple[int, str]]:
    """Every started program but `gh` and `git`, and where."""
    places = _places(tree)
    started = [(node, _text(_words(node)[0])) for node in _subprocess_calls(tree)]
    return [
        (node.lineno, f"program {word}{places.get(node, '')}")
        for node, word in started
        if word not in {"gh", "git"}
    ]


def _not_allowed(path: Path, found: list[tuple[int, str]]) -> list[str]:
    return [f"{line}: {what}" for line, what in found if (path.name, what) not in _ALLOWED]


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
    """They change GitHub objects only, and no file on disk; the exceptions are in `_ALLOWED`."""
    bad = _not_allowed(path, _written(_tree(path)))
    assert not bad, f"write through gh only; found on disk: {bad}"


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_a_script_starts_only_gh_or_git(path):
    """No shell, and the program is `gh` or `git`; the exceptions are in `_ALLOWED`."""
    tree = _tree(path)
    bad = _not_allowed(path, _programs(tree))
    for node in _subprocess_calls(tree):
        shell = next((kw.value for kw in node.keywords if kw.arg == "shell"), None)
        if shell is not None and not (isinstance(shell, ast.Constant) and shell.value is False):
            bad.append(f"{node.lineno}: shell={ast.dump(shell)}")
    assert not bad, f"only gh or git, as a list without a shell: {bad}"


@pytest.mark.parametrize("path", _SCRIPTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_a_script_runs_no_git_that_changes_the_tree(path):
    """git is there to read, and never forces; the exceptions are in `_ALLOWED`."""
    for sub, words in _git_calls(_tree(path)):
        forced = [
            text for word in words if (text := _text(word)).startswith(("--force", "-f", "+"))
        ]
        assert not forced, f"no forced git: {forced}"
        if (path.name, f"git {sub}") in _ALLOWED:
            continue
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
    assert "os.getenv" not in source, "a token from the environment"
    if (path.name, "os.environ") not in _ALLOWED:
        assert "os.environ" not in source, "a token from the environment"


def test_every_exception_is_still_needed():
    found = set()
    for path in _SCRIPTS:
        tree = _tree(path)
        found |= {(path.name, what) for _, what in _written(tree) + _programs(tree)}
        found |= {(path.name, f"git {sub}") for sub, _ in _git_calls(tree)}
        if "os.environ" in path.read_text(encoding="utf-8"):
            found.add((path.name, "os.environ"))
    old = set(_ALLOWED) - found
    assert not old, f"no longer needed: {sorted(old)}"
