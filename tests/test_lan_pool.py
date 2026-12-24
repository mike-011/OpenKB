"""Lint for the LAN fake-pool rule (docs/golden-principles.md, hard rule #77).

Every RFC1918 address literal in tracked sources must come from the approved
fake pool the doc names (``192.168.0.0/24``). A deliberate negative input is
allowed only when its line carries a ``lan-pool-exempt`` marker comment naming
it as intentional, so the next reader does not re-file it as a leak. Failure
messages carry remediation (rule + why + how to fix) so the guidance lands
directly in agent context.

Values the owner has already ruled fictional are listed in the same doc under
"Known-fictional values — do not re-flag"; that list grants no new exemptions.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
from pathlib import Path

import openkb

_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_DOC = _REPO_ROOT / "docs" / "golden-principles.md"
EXEMPT_MARKER = "lan-pool-exempt"

# The pool is parsed from the doc (single source of truth), not duplicated.
_POOL_IN_DOC = re.compile(r"^- LAN addresses:.*`(\d+\.\d+\.\d+\.\d+/\d+)`", re.MULTILINE)
# RFC1918 families only: loopback (127.0.0.1), the bind wildcard (0.0.0.0)
# and public resolvers are not personal LAN infra. Escaped-dot regex sources
# (e.g. the mask_endpoint pattern) do not match: a backslash is not a dot.
_LAN_LITERAL = re.compile(
    r"(?<![\d.])("
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r")(?![\d.])"
)

# Deliberate negative inputs for the detector tests below: out of pool on
# purpose, annotated the way the rule requires (marker on the same line).
_NEGATIVE_LAN = "192.168.9.9"  # lan-pool-exempt: deliberate negative input
_NEGATIVE_RFC1918 = "10.0.0.5"  # lan-pool-exempt: deliberate negative input


def _pool_from_doc(text: str) -> ipaddress.IPv4Network:
    match = _POOL_IN_DOC.search(text)
    if match is None:
        raise AssertionError(
            "docs/golden-principles.md no longer states the LAN pool. Keep "
            "the bullet '- LAN addresses: ... `<network>`' intact: this lint "
            "takes its pool from there (data hygiene, hard rule #77)."
        )
    return ipaddress.IPv4Network(match.group(1))


def _violations(text: str, pool: ipaddress.IPv4Network) -> list[tuple[int, str]]:
    """(line number, literal) for out-of-pool LAN literals lacking a marker."""
    bad: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if EXEMPT_MARKER in line:
            continue
        for match in _LAN_LITERAL.finditer(line):
            literal = match.group(1)
            try:
                in_pool = ipaddress.ip_address(literal) in pool
            except ValueError:  # unparseable junk still looks like infra
                in_pool = False
            if not in_pool:
                bad.append((lineno, literal))
    return bad


def _tracked_text_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise AssertionError(
            "git ls-files failed, so this lint cannot list tracked sources. "
            "Run the suite from a git checkout (CI does)."
        ) from exc
    files: list[Path] = []
    for name in out.stdout.decode().split("\0"):
        if not name:
            continue
        path = root / name
        try:
            path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # binary or unreadable — fixtures live in text
        files.append(path)
    return files


def test_pool_comes_from_the_doc_bullet():
    parsed = _pool_from_doc("- LAN addresses: random addresses from `192.168.0.0/24`\n")
    assert parsed == ipaddress.ip_network("192.168.0.0/24")
    live = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    assert live == ipaddress.ip_network("192.168.0.0/24")


def test_detector_flags_out_of_pool_literals():
    pool = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    assert _violations(f"endpoint http://{_NEGATIVE_LAN}:8081", pool) == [(1, _NEGATIVE_LAN)]


def test_detector_flags_every_rfc1918_family():
    pool = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    assert _violations(f"host {_NEGATIVE_RFC1918}", pool) == [(1, _NEGATIVE_RFC1918)]


def test_detector_accepts_pool_values():
    pool = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    assert _violations("api-base http://192.168.0.203:11434", pool) == []


def test_annotated_negative_input_is_exempt():
    pool = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    line = f"host {_NEGATIVE_LAN}  # {EXEMPT_MARKER}: deliberate negative input"
    assert _violations(line, pool) == []


def test_escaped_pattern_and_wildcards_are_not_literals():
    pool = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    text = r"re.sub(r'192\.168\.\d+\.\d+', placeholder, url)" + "\nhost 192.168.x.y"
    assert _violations(text, pool) == []


def test_tracked_sources_stay_in_the_lan_pool():
    files = _tracked_text_files(_REPO_ROOT)
    assert files, f"no text files found under {_REPO_ROOT} — the scan would be vacuous"
    pool = _pool_from_doc(_DOC.read_text(encoding="utf-8"))
    offenders: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for lineno, literal in _violations(text, pool):
            rel = path.relative_to(_REPO_ROOT).as_posix()
            offenders.append(f"  - {rel}:{lineno}: {literal}")
    if offenders:
        raise AssertionError(
            f"LAN literals outside the approved fake pool {pool}:\n" + "\n".join(offenders) + "\n\n"
            "Why: docs/golden-principles.md (data hygiene, hard rule #77) — "
            "the repo is public, so every example/fixture value comes from "
            "the approved fake pools, never from anything that could be a "
            "calque of real infra.\n"
            "How to fix: replace each literal with a random address from "
            f"{pool} (the 192.168.0.203 placeholder family). If a value must "
            f"stay out of pool as a deliberate negative input, put a "
            f"'{EXEMPT_MARKER}' marker comment on the same line naming it as "
            "intentional."
        )
