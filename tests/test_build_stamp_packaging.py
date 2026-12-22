"""Packaging wiring for the build stamp (#202).

The v0.5.1 defect: ``openkb/_build_stamp`` / ``openkb/_build_channel`` are
git-ignored build-host state and were missing from the hatch ``artifacts``
list, and no workflow ran ``scripts/stamp_build.py`` before building — so
every wheel silently carried the ``dev · dev`` fallback. These tests pin the
two halves of the fix:

1. the stamp files ship in the sdist/wheel (hatch ``artifacts``), and
2. every CI job that builds a distribution stamps first.

The runtime half (an installed wheel carries a real stamp) is guarded by
``.github/scripts/boot_smoke.py`` against the wheel CI actually builds.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import openkb.version as ver

REPO_ROOT = Path(__file__).resolve().parent.parent

# Distribution build commands that must be preceded by a stamp step.
_BUILD_RE = re.compile(r"\bpython3? -m build\b|\buv build\b")


def _hatch_build_section() -> str:
    """The ``[tool.hatch.build]`` section of pyproject.toml (up to the next section)."""
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    tail = text.split("[tool.hatch.build]", 1)[1]
    return tail.split("\n[", 1)[0]


def _jobs() -> list[tuple[str, str, list[dict]]]:
    """(workflow name, job id, steps) for every workflow job."""
    out = []
    for wf in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        doc = yaml.safe_load(wf.read_text(encoding="utf-8"))
        for job_id, job in (doc.get("jobs") or {}).items():
            out.append((wf.name, job_id, job.get("steps") or []))
    return out


class TestStampFilesShipInDist:
    def test_hatch_artifacts_cover_stamp_files(self):
        section = _hatch_build_section()
        for name in ("openkb/_build_stamp", "openkb/_build_channel"):
            assert f'"{name}"' in section, (
                f"{name} is git-ignored build-host state and must ship via "
                f"hatch artifacts (the v0.5.1 wheel defect: [tool.hatch.build])"
            )
        # The line being edited also carries the Workbench bundle; guard it.
        assert '"openkb/web/**"' in section

    def test_artifacts_cover_files_version_module_reads(self):
        """The files ``openkb.version`` reads at runtime must be the ones that ship."""
        section = _hatch_build_section()
        read_names = {ver._STAMP_FILE.name, ver._CHANNEL_FILE.name}
        assert read_names == {"_build_stamp", "_build_channel"}
        for name in read_names:
            assert f'"openkb/{name}"' in section


class TestWorkflowsStampBeforeDistributionBuild:
    def test_every_distribution_build_is_stamped(self):
        """Each job building a wheel/sdist must run scripts/stamp_build.py first."""
        offenders = []
        for wf_name, job_id, steps in _jobs():
            for i, step in enumerate(steps):
                run = step.get("run") or ""
                match = _BUILD_RE.search(run)
                if not match:
                    continue
                stamped = "stamp_build.py" in run[: match.start()]
                stamped |= any("stamp_build.py" in (s.get("run") or "") for s in steps[:i])
                if not stamped:
                    offenders.append(f"{wf_name}:{job_id}")
        assert not offenders, (
            f"distribution builds without a prior stamp step: {offenders} — "
            f"every wheel from these jobs reports the dev fallback (#202)"
        )

    def test_known_builders_are_covered(self):
        """publish.yml and ci.yml actually contain build jobs (test sanity)."""
        builders = {
            job_id
            for wf_name, job_id, steps in _jobs()
            if any(_BUILD_RE.search(s.get("run") or "") for s in steps)
        }
        assert {"publish", "container-smoke", "web-e2e"} <= builders
