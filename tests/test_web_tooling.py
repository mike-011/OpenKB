"""The frontend checks of CI and the port of the browser tests (#651)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _job(name: str) -> str:
    """Text of one job of the CI workflow."""
    lines = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8").splitlines()
    start = lines.index(f"  {name}:") + 1
    end = next(
        (i for i in range(start, len(lines)) if lines[i][:2] == "  " and lines[i][2:3].isalpha()),
        len(lines),
    )
    return "\n".join(lines[start:end])


def test_web_job_runs_the_lint():
    assert "run: npm run lint" in _job("web")


def test_port_of_the_browser_tests_can_be_changed():
    config = (ROOT / "frontend" / "playwright.config.ts").read_text(encoding="utf-8")
    assert 'process.env.E2E_PORT ?? "8123"' in config
    # The default is written once: the server, its address and the tests use it.
    assert config.count("8123") == 1
