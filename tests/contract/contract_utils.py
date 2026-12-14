"""Reusable helpers for the contract tests in ``tests/contract/``.

Contract tests exercise the REAL pinned dependency objects (no mocks, offline)
at the call surface production code uses. :func:`audit_call_kwargs` is the
machine-checkable mirror of that surface: it walks a production module's AST
and reports every keyword passed to a named call that the real signature does
not declare — so a renamed/misspelled kwarg cannot survive a mock-based suite
(the `P1` class of contract break QA proved on #227).
"""

from __future__ import annotations

import ast
import importlib
import inspect
import os
from pathlib import Path

import pytest


def audit_call_kwargs(
    source_path: Path, targets: dict[str, inspect.Signature]
) -> tuple[dict[str, int], list[tuple[str, int, list[str]]]]:
    """Check keyword arguments at call sites against the real signatures.

    ``targets`` maps a call name (attribute or bare name, e.g.
    ``"get_document"``) to the real ``inspect.Signature`` it must satisfy.
    Returns ``(seen, offenders)`` where ``seen`` counts matched call sites per
    target name and ``offenders`` is ``(name, lineno, unknown_kwargs)`` per
    call site passing a keyword the real signature does not declare.
    ``**kwargs``-style splats are not statically knowable and are skipped.
    """
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    seen = {name: 0 for name in targets}
    offenders: list[tuple[str, int, list[str]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name not in targets:
            continue
        seen[name] += 1
        params = targets[name].parameters
        unknown = sorted(kw.arg for kw in node.keywords if kw.arg and kw.arg not in params)
        if unknown:
            offenders.append((name, node.lineno, unknown))
    return seen, offenders


def assert_call_kwargs_match(source_path: Path, targets: dict[str, inspect.Signature]) -> None:
    """Assert every keyword at each matched call site exists in the real signature.

    Also requires every target name to match at least one call site, so the
    audit cannot pass vacuously when a call site is renamed away.
    """
    seen, offenders = audit_call_kwargs(source_path, targets)
    missing = sorted(name for name, count in seen.items() if count == 0)
    assert not missing, (
        f"{source_path.name}: expected at least one call site for {missing} — "
        "without it the keyword audit would silently cover nothing"
    )
    if offenders:
        lines = [
            f"  {name}(...) line {lineno}: unknown kwargs {unknown} "
            f"(real parameters: {sorted(targets[name].parameters)})"
            for name, lineno, unknown in offenders
        ]
        raise AssertionError(
            f"{source_path.name} passes keywords the pinned dependency does not declare:\n"
            + "\n".join(lines)
        )


def require_sdk(module_name: str):
    """Import an optional connector SDK, skipping when its extra is absent.

    The gdrive/onedrive SDKs are not part of the ``dev``/``api`` CI install, so
    those contract tests use this helper to skip there. When the
    ``OPENKB_CONTRACT_EXTRAS_REQUIRED`` env var is set (as in the
    ``contract-extras`` CI job) a missing SDK becomes an ImportError — a RED
    test — instead of a silent skip, so the connector boundary cannot quietly
    revert to mock-only coverage (the trap QA documented on #227).
    """
    if os.environ.get("OPENKB_CONTRACT_EXTRAS_REQUIRED"):
        return importlib.import_module(module_name)
    return pytest.importorskip(module_name)
