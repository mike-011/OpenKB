"""The container files name the same versions as the rest of the project (#1005).

The image itself is built and started by `.github/scripts/container_check.sh`.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import yaml

import openkb

_ROOT = Path(openkb.__file__).resolve().parents[1]
_DOCKERFILE = (_ROOT / "Dockerfile").read_text(encoding="utf-8")
_COMPOSE = yaml.safe_load((_ROOT / "compose.yaml").read_text(encoding="utf-8"))
_CI = yaml.safe_load((_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
_PROJECT = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _ci_versions(action: str, key: str) -> set[str]:
    steps = [step for job in _CI["jobs"].values() for step in job["steps"]]
    return {
        step["with"][key]
        for step in steps
        if action in step.get("uses", "") and key in step.get("with", {})
    }


def test_every_base_image_is_pinned_and_python_is_one_image():
    images = re.findall(r"^FROM (\S+)", _DOCKERFILE, re.MULTILINE)
    assert len(images) == 3
    assert [i for i in images if not re.fullmatch(r"\w+:[\w.-]+@sha256:[0-9a-f]{64}", i)] == []
    node, *python = images
    assert len(set(python)) == 1, "the environment is copied, so both need the same Python"
    [tested] = _ci_versions("setup-", "python-version")
    assert re.match(r"python:(\d+\.\d+)\.", python[0]).group(1) == main, (
        "the version of the job check"
    )
    assert _ci_versions("setup-node", "node-version") == {re.match(r"node:(\d+)\.", node).group(1)}


def test_uv_is_the_version_of_ci():
    assert set(re.findall(r"uv==(\S+)", _DOCKERFILE)) == _ci_versions("setup-uv", "version")


def test_the_image_has_the_web_interface_and_every_connector():
    wanted = set(_PROJECT["optional-dependencies"]) - {"dev", "mutation", "api"}
    syncs = re.findall(r"uv sync (--locked .*)", _DOCKERFILE)
    assert len(syncs) == 2
    for line in syncs:
        assert set(re.findall(r"--extra (\w+)", line)) == wanted


def test_the_health_check_does_not_depend_on_the_allowed_hosts():
    """A 400 for 127.0.0.1 is an answer of a healthy server behind a proxy."""
    command = json.loads(re.search(r"^HEALTHCHECK .*\\\n\s+CMD (.*)$", _DOCKERFILE, re.M).group(1))

    class Answer(BaseHTTPRequestHandler):
        status = 400

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(self.status)
            self.end_headers()

        def log_message(self, *_args: object) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    code = command[2].replace("7566", str(server.server_port))
    try:
        for status, result in ((200, 0), (400, 0), (500, 1)):
            Answer.status = status
            assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == result
    finally:
        server.shutdown()
        server.server_close()


def test_the_example_opens_no_server_by_accident():
    service = _COMPOSE["services"]["openkb"]
    assert all(port.startswith("127.0.0.1:") for port in service["ports"])
    assert ":?" in service["environment"]["OPENKB_API_TOKEN"], "compose must stop without a token"
    assert service["cap_drop"] == ["ALL"]
    assert re.search(r"^USER openkb$", _DOCKERFILE, re.MULTILINE)
