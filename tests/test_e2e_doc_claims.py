"""Guard docs/e2e-functional.md against claiming coverage the suite lacks (#213).

The doc is the functional suite's contract with its readers. Three mechanical
rules (failure messages carry remediation, pattern: tests/test_file_size.py):

1. The headline claim stays scoped — the blanket "every page and flow" claim
   was false: upload, delete execution, recompile, lint, connector binding and
   credential save were never clicked or submitted by any test.
2. A "## Not covered" section names every undriven flow, so the gap is
   documented instead of hidden.
3. Every test count the doc states matches `frontend/e2e/functional.spec.ts`.

The upload entry additionally carries a two-way drift guard: the moment a spec
drives `setInputFiles`, the "Not covered" claim goes stale and the doc must be
updated in the same change.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DOC = _REPO_ROOT / "docs" / "e2e-functional.md"
_E2E_DIR = _REPO_ROOT / "frontend" / "e2e"
_SPEC = _E2E_DIR / "functional.spec.ts"

# The blanket claim that started #213.
_BLANKET_CLAIM = "every page and flow"

# Every undriven flow the "## Not covered" section must name (matched
# case-insensitively against the section text).
_NOT_COVERED_KEYWORDS = (
    "document delete",
    "kb delete",
    "recompile",
    "structure check",
    "connector",
    "credential save",
    "page save",
    "page delete",
    "document source",
    "watch stop",
    "slash-command",
)


def _doc_text() -> str:
    return _DOC.read_text(encoding="utf-8")


def _not_covered_section(doc: str) -> str | None:
    match = re.search(r"^## Not covered\b.*?(?=^## |\Z)", doc, re.DOTALL | re.MULTILINE)
    return match.group(0) if match else None


def test_headline_claim_stays_scoped():
    doc = _doc_text()
    assert _BLANKET_CLAIM not in doc, (
        f"docs/e2e-functional.md still claims {_BLANKET_CLAIM!r}, but the suite "
        "drives only the flows it clicks/submits. Reword the headline to scope "
        "the claim and name the undriven flows under '## Not covered' (see #213)."
    )


def test_not_covered_section_names_every_undriven_flow():
    section = _not_covered_section(_doc_text())
    assert section is not None, (
        "docs/e2e-functional.md has no '## Not covered' section. Add one naming "
        "every flow no test drives: document/KB/page delete, recompile, "
        "lint (Structure check), connector bind/sync/remove, credential save, "
        "page save, document source, watch stop and the chat slash-command "
        "artifacts (see #213)."
    )
    missing = [kw for kw in _NOT_COVERED_KEYWORDS if kw not in section.lower()]
    assert not missing, (
        "The '## Not covered' section of docs/e2e-functional.md does not name "
        f"these undriven flows: {missing}. Add each one (the keyword check is "
        "case-insensitive), or drop the section entry in the same change that "
        "starts driving the flow."
    )


def test_upload_gap_claim_matches_the_specs():
    specs = sorted(_E2E_DIR.glob("*.spec.ts"))
    assert specs, f"no Playwright specs found under {_E2E_DIR} — the check is vacuous"
    driven = any("setInputFiles" in p.read_text(encoding="utf-8") for p in specs)
    named_as_gap = "**upload**" in (_not_covered_section(_doc_text()) or "")
    assert driven != named_as_gap, (
        "docs/e2e-functional.md must name **upload** under '## Not covered' exactly "
        "when no spec drives an upload (setInputFiles). Change the doc and the "
        "specs together."
    )


def test_stated_test_count_matches_the_spec():
    spec_text = _SPEC.read_text(encoding="utf-8")
    spec_tests = len(re.findall(r"^\s*test\(", spec_text, re.MULTILINE))
    assert spec_tests, f"no tests found in {_SPEC} — the check is vacuous"
    stated = [int(n) for n in re.findall(r"(\d+)\s+tests\b", _doc_text())]
    assert stated, "docs/e2e-functional.md must state its test count ('(N tests)')"
    assert set(stated) == {spec_tests}, (
        f"docs/e2e-functional.md states test counts {sorted(set(stated))}, but "
        f"{_SPEC.name} defines {spec_tests} "
        "(grep -c '^\\s*test(' frontend/e2e/functional.spec.ts). Update every "
        "'N tests' mention in the doc to the real count."
    )
