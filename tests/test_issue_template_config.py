"""Guard the GitHub issue-chooser configuration.

`.github/ISSUE_TEMPLATE/config.yml` carries two promises (issue #188): blank
issues are disabled — every issue goes through the Task form or Feedback — and the
chooser points vulnerability reports at GitHub's private security-advisory
form instead of a public issue (see SECURITY.md).
"""

from __future__ import annotations

from pathlib import Path

import yaml

import openkb

# Resolve the repo root from the imported package (not path math relative to
# this file) so the gate cannot go silently vacuous if this file moves.
_REPO_ROOT = Path(openkb.__file__).resolve().parent.parent
_CONFIG = _REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml"


def _load_config() -> dict:
    assert _CONFIG.is_file(), (
        f"missing {_CONFIG.relative_to(_REPO_ROOT)} — the issue chooser needs "
        "it so blank issues stay disabled and vulnerability reports go to the "
        "private form (issue #188; see SECURITY.md)."
    )
    data = yaml.safe_load(_CONFIG.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{_CONFIG.name} must be a YAML mapping"
    return data


def test_the_task_form_asks_for_what_a_ticket_needs():
    """The parts of "Definition of Ready" in CONTRIBUTING.md (#1149).

    GitHub does not show a form with a double id or label.
    """
    form = yaml.safe_load((_CONFIG.parent / "task-form.yml").read_text(encoding="utf-8"))
    fields = [field for field in form["body"] if field["type"] != "markdown"]
    ids = [field["id"] for field in fields]
    required = {f["id"] for f in fields if f.get("validations", {}).get("required")}

    assert form["name"] and form["description"]
    assert ids == ["goal", "done", "verify", "blockers", "estimate", "notes"]
    assert required == {"goal", "done", "verify"}, "a reporter does not have to estimate"
    labels = [field["attributes"]["label"] for field in fields]
    assert len(set(labels)) == len(labels)


def test_blank_issues_are_disabled():
    cfg = _load_config()
    assert cfg.get("blank_issues_enabled") is False, (
        "blank_issues_enabled must be false in the issue-chooser config: "
        "every issue goes through the Task form or Feedback (issue #188)."
    )


def test_contact_links_point_to_private_reporting():
    cfg = _load_config()
    links = cfg.get("contact_links")
    assert isinstance(links, list) and links, (
        "the issue-chooser config must define contact_links so the chooser "
        "carries the pointer to private reporting (issue #188)."
    )
    for link in links:
        assert {"name", "url", "about"} <= set(link), (
            f"every contact link needs name, url and about; got {sorted(link)}"
        )
    private = [link for link in links if "/security/advisories" in str(link.get("url", ""))]
    assert private, (
        "at least one contact link must point at GitHub's private security-"
        "advisory form (url contains /security/advisories) so vulnerability "
        "reports never start as public issues (issue #188; see SECURITY.md)."
    )
