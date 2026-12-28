"""The real command line starts no install for a logger of a knowledge base (#972).

A stand-in for ``pip`` writes down that it was started. No package is installed and nothing
leaves this computer.
"""

from __future__ import annotations

import pytest
from test_llm_gateway_hosts import _make_kb, _openkb, servers  # noqa: F401

pytestmark = pytest.mark.contract

QUESTION = "What restarts?"
MODULES = {"sentry": "sentry_sdk", "slack": "slack_bolt", "supabase": "supabase"}
MISSING = 'raise ImportError("not installed in this test")\n'
SUPABASE = """
import os
class Client:
    def table(self, name): return self
    def insert(self, row): return self.write(row)
    def upsert(self, row, on_conflict): return self.write(row)
    def execute(self): return (None, 0)
    def write(self, row):
        with open(os.environ["STAND_IN_ROWS"], "a", encoding="utf-8") as rows:
            rows.write(f"{row}\\n")
        return self
def create_client(url, key): return Client()
"""


@pytest.fixture
def stand_ins(tmp_path, monkeypatch):
    """``(folder, file)``: modules in the folder come first; pip writes to the file."""
    folder, started = tmp_path / "stand-ins", tmp_path / "pip-was-started.txt"
    (folder / "pip").mkdir(parents=True)
    (folder / "pip" / "__init__.py").write_text("")
    (folder / "pip" / "__main__.py").write_text(
        f"import sys\nopen({str(started)!r}, 'a').write(' '.join(sys.argv[1:]))\nsys.exit(1)\n"
    )
    for module in MODULES.values():
        (folder / f"{module}.py").write_text(MISSING)
    monkeypatch.setenv("PYTHONPATH", str(folder))
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("STAND_IN_ROWS", str(tmp_path / "rows.txt"))
    return folder, started


def _query(tmp_path, servers, block: str):  # noqa: F811
    gateway = servers["gateway"][0]
    kb = _make_kb(tmp_path, f"model: openai/x\ngateway_api_base: {gateway}/v1\nlitellm: {block}\n")
    with (kb / ".env").open("a") as env:
        env.write(
            "SENTRY_DSN=https://k@errors.example.org/1\nSUPABASE_URL=https://db.example.org\n"
        )
        env.write("SUPABASE_KEY=k\nSLACK_API_TOKEN=t\nSLACK_API_SECRET=s\nSLACK_API_CHANNEL=c\n")
    return _openkb(tmp_path, kb, servers["provider"][0], ["query", QUESTION])[0]


def test_no_install_is_started_and_the_command_goes_on(tmp_path, servers, stand_ins):  # noqa: F811
    """One logger in each list; tests/test_logger_installs.py has every combination."""
    lists = {
        "success_callback": "sentry",
        "failure_callback": "slack",
        "input_callback": "supabase",
    }
    block = ", ".join(f"{key}: [{name}]" for key, name in lists.items())
    done = _query(tmp_path, servers, f"{{{block}}}")
    assert not stand_ins[1].exists(), stand_ins[1].read_text()
    assert "Stub answer." in done.stdout and len(servers["gateway"][1]) == 1, done.stderr
    lines = [line for line in done.stderr.splitlines() if "is left out" in line]
    assert len(lines) == 3
    for key, name in lists.items():
        assert sum(f"The logger {name} (litellm: {key} in config.yaml)" in x for x in lines) == 1


def test_with_the_package_the_logger_works(tmp_path, servers, stand_ins):  # noqa: F811
    (stand_ins[0] / "supabase.py").write_text(SUPABASE)
    done = _query(tmp_path, servers, "{input_callback: [supabase]}")
    assert "Stub answer." in done.stdout and "is left out" not in done.stderr
    assert QUESTION in (tmp_path / "rows.txt").read_text(encoding="utf-8")
    assert not stand_ins[1].exists()
