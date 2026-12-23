"""Tests for build versioning (#81): stamp format, counter, resolution."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

import openkb.version as ver


def _load_stamp_build():
    """Import ``scripts/stamp_build.py`` (not a package module) for testing."""
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "scripts" / "stamp_build.py"
    spec = importlib.util.spec_from_file_location("stamp_build", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestMakeStamp:
    def test_format(self):
        stamp = ver.make_stamp(datetime(2026, 11, 23, 17, 45, tzinfo=timezone.utc), 0)
        assert stamp == "20261123-1745-000"
        assert ver.is_release_stamp(stamp)

    def test_counter_width(self):
        assert (
            ver.make_stamp(datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc), 7)
            == "20261123-0000-007"
        )

    def test_counter_out_of_range(self):
        with pytest.raises(ValueError):
            ver.make_stamp(datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc), 1000)


class TestBuildStampResolution:
    def test_env_override_wins(self, monkeypatch, tmp_path: Path):
        monkeypatch.setenv("OPENKB_BUILD_STAMP", "20261123-1745-003")
        assert ver.build_stamp() == "20261123-1745-003"

    def test_fallback_dev(self, monkeypatch):
        monkeypatch.delenv("OPENKB_BUILD_STAMP", raising=False)
        monkeypatch.setattr(ver, "_STAMP_FILE", Path("/nonexistent/_build_stamp"))
        assert ver.build_stamp() == "dev"
        assert not ver.is_release_stamp("dev")


class TestVersionPayload:
    def test_info_shape(self, monkeypatch):
        monkeypatch.setenv("OPENKB_BUILD_STAMP", "20261123-1745-000")
        monkeypatch.setenv("OPENKB_BUILD_CHANNEL", "stable")
        info = ver.version_info()
        assert set(info) == {"version", "build", "channel", "train"}
        assert info["build"] == "20261123-1745-000"
        assert info["channel"] == "stable"
        assert info["train"].endswith("· 20261123-1745-000 · stable")
        assert ver.version_string() == info["train"]

    def test_channel_dev_without_stamp(self, monkeypatch):
        monkeypatch.delenv("OPENKB_BUILD_STAMP", raising=False)
        monkeypatch.delenv("OPENKB_BUILD_CHANNEL", raising=False)
        monkeypatch.setattr(ver, "_STAMP_FILE", Path("/nonexistent/_build_stamp"))
        monkeypatch.setattr(ver, "_CHANNEL_FILE", Path("/nonexistent/_build_channel"))
        assert ver.channel() == "dev"

    def test_channel_env_override(self, monkeypatch):
        monkeypatch.setenv("OPENKB_BUILD_CHANNEL", "stable")
        assert ver.channel() == "stable"


class TestCounterFile:
    def test_increments_and_resets_by_day(self, tmp_path: Path):
        mod = _load_stamp_build()

        counter = tmp_path / ".build-counter"
        assert mod.next_counter(counter, "20261123") == 0
        assert mod.next_counter(counter, "20261123") == 1
        assert mod.next_counter(counter, "20261123") == 2
        assert mod.next_counter(counter, "20261124") == 0


class TestStampBuildDryRun:
    """``scripts/stamp_build.py --dry-run`` must be side-effect free (#208)."""

    def test_dry_run_does_not_touch_counter_file_or_output(
        self, tmp_path: Path, monkeypatch, capsys
    ):
        mod = _load_stamp_build()
        counter = tmp_path / ".build-counter"
        out_dir = tmp_path / "openkb"
        out_dir.mkdir()
        out = out_dir / "_build_stamp"

        monkeypatch.setattr(
            sys,
            "argv",
            [
                "stamp_build.py",
                "--dry-run",
                "--counter-file",
                str(counter),
                "--out",
                str(out),
            ],
        )
        assert mod.main() == 0
        # A dry run must not consume the day's build counter, and must not
        # write the stamp or channel files.
        assert not counter.exists()
        assert not out.exists()
        assert not (out_dir / "_build_channel").exists()
        assert capsys.readouterr().out.strip().endswith(" dev")

        # The dry run must not have consumed the counter: the next real run
        # still stamps the day's first build (NNN=000).
        monkeypatch.setattr(
            sys,
            "argv",
            ["stamp_build.py", "--counter-file", str(counter), "--out", str(out)],
        )
        assert mod.main() == 0
        assert out.read_text(encoding="utf-8").strip().endswith("-000")
