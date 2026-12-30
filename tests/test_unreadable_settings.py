"""A ``config.yaml`` or ``global.yaml`` that cannot be read is one clear error (#852)."""

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb import config
from openkb.api import create_app
from openkb.cli import cli

# Two kinds of broken file, and the reason each must give.
BROKEN = {
    "impossible-date": ("model: 2026-02-30\n", "day is out of range for month"),
    "syntax": ("model: [a\nlanguage: en\n", "(line 2, column 9)"),
}
NO_MAPPING = "the file is not 'key: value' lines"


@pytest.fixture(params=list(BROKEN))
def broken(request):
    return BROKEN[request.param]


def _make_kb(root, name):
    kb = root / name
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-5.4\n", encoding="utf-8")
    # One indexed document, so that query and lint do not stop before the settings.
    (kb / ".openkb" / "hashes.json").write_text(
        '{"abc": {"name": "note.md", "type": "md"}}', encoding="utf-8"
    )
    return kb


@pytest.fixture
def kbs(tmp_path, monkeypatch):
    """Two knowledge bases, ``bad`` and ``good``, under the API root."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    return _make_kb(tmp_path, "bad"), _make_kb(tmp_path, "good")


def _break(which, kb, text):
    path = kb / ".openkb" / "config.yaml" if which == "config.yaml" else config.GLOBAL_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _assert_one_line(result, path, reason):
    assert result.exit_code == 1, result.output
    errors = [line for line in result.output.splitlines() if line.startswith("Error:")]
    assert len(errors) == 1, result.output
    assert str(path) in errors[0] and reason in errors[0]
    assert "Traceback" not in result.output


@pytest.mark.parametrize("which", ["config.yaml", "global.yaml"])
@pytest.mark.parametrize(
    "command",
    [["query", "q"], ["chat"], ["lint"], ["add", "note.md"], ["recompile", "--all", "--yes"]],
    ids=lambda command: " ".join(command),
)
def test_command_ends_with_one_line(kbs, broken, which, command):
    kb, _ = kbs
    text, reason = broken
    path = _break(which, kb, text)

    with CliRunner().isolated_filesystem():
        open("note.md", "w").close()
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), *command])

    _assert_one_line(result, path, reason)
    assert path.read_text(encoding="utf-8") == text


def test_source_list_reads_only_the_kb_file(kbs, broken):
    kb, _ = kbs
    text, reason = broken
    path = _break("config.yaml", kb, text)

    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "source", "list"])

    _assert_one_line(result, path, reason)


def test_init_writes_nothing_with_a_broken_global_file(tmp_path, broken):
    text, reason = broken
    config.GLOBAL_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config.GLOBAL_CONFIG_PATH.write_text(text, encoding="utf-8")
    root = tmp_path / "new"
    root.mkdir()

    result = CliRunner().invoke(cli, ["--kb-dir", str(root), "init"], input="\n")

    _assert_one_line(result, config.GLOBAL_CONFIG_PATH, reason)
    assert list(root.iterdir()) == []


def test_api_init_writes_nothing_with_a_broken_global_file(kbs, broken):
    _break("global.yaml", kbs[0], broken[0])
    client = TestClient(create_app(), base_url="http://localhost")

    response = client.post("/api/v1/init", json={"kb": "new"})

    assert response.status_code == 500
    assert response.json()["detail"].startswith("Cannot read global.yaml: ")
    assert not (kbs[0].parent / "new").exists()


def test_watch_goes_on_when_the_settings_break(kbs, broken, monkeypatch):
    """The callback runs in a thread of the watch, where an error was a traceback (#877)."""
    kb, _ = kbs
    text, reason = broken

    def watch(raw_dir, callback):
        for name in ("one.md", "two.md"):
            (raw_dir / name).write_text("text", encoding="utf-8")
        _break("config.yaml", kb, text)
        callback([str(raw_dir / "one.md"), str(raw_dir / "two.md")])

    monkeypatch.setattr("openkb.watcher.watch_directory", watch)

    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "watch"])

    assert result.exit_code == 0, result.output
    assert result.output.count(reason) == 2
    assert "Not added: one.md" in result.output and "Not added: two.md" in result.output


@pytest.mark.parametrize(
    "content, reason",
    [(b"model: \xff\n", "utf-8"), (b"model: a\x07\n", "special characters are not allowed")],
    ids=["not-utf8", "control-character"],
)
def test_other_loader_errors_are_reported_too(kbs, content, reason):
    kb, _ = kbs
    path = kb / ".openkb" / "config.yaml"
    path.write_bytes(content)

    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "query", "q"])

    _assert_one_line(result, path, reason)


REQUESTS = {
    "settings": ("get", "/api/v1/kb/config?kb=bad", None),
    "settings-patch": ("patch", "/api/v1/kb/config", {"kb": "bad", "config": {"language": "de"}}),
    "query": ("post", "/api/v1/query", {"kb": "bad", "question": "q", "stream": False}),
    "chat": ("post", "/api/v1/chat", {"kb": "bad", "message": "q", "stream": False}),
    "sources": ("get", "/api/v1/connectors?kb=bad", None),
}


def _call(client, name):
    method, url, body = REQUESTS[name]
    return client.request(method, url, json=body)


@pytest.mark.parametrize("name", list(REQUESTS))
def test_api_names_the_file_and_the_reason(kbs, broken, name):
    kb, _ = kbs
    text, reason = broken
    path = _break("config.yaml", kb, text)

    response = _call(TestClient(create_app(), base_url="http://localhost"), name)

    detail = response.json()["detail"]
    assert response.status_code == 500
    assert detail.startswith("Cannot read config.yaml: ") and reason in detail
    assert str(kb.parent) not in response.text
    assert path.read_text(encoding="utf-8") == text


def test_api_keeps_serving_the_other_knowledge_bases(kbs, broken):
    _break("config.yaml", kbs[0], broken[0])
    client = TestClient(create_app(), base_url="http://localhost")

    assert client.get("/api/v1/kb/config?kb=good").status_code == 200
    assert client.get("/api/v1/kbs").status_code == 200


@pytest.mark.parametrize("url", ["/api/v1/kbs", "/api/v1/kb/config?kb=good", "/api/v1/config"])
def test_api_names_a_broken_global_file(kbs, broken, url):
    text, reason = broken
    path = _break("global.yaml", kbs[0], text)

    response = TestClient(create_app(), base_url="http://localhost").get(url)

    detail = response.json()["detail"]
    assert response.status_code == 500
    assert detail.startswith("Cannot read global.yaml: ") and reason in detail
    assert str(path.parent) not in response.text
    assert path.read_text(encoding="utf-8") == text


# A file the loader reads, but which holds no settings to change (#852).
NOT_MAPPINGS = {"list": "- a\n", "text": "just text\n", "number": "5\n", "empty-list": "[]\n"}


@pytest.mark.parametrize("name", ["settings-patch", "sources"])
@pytest.mark.parametrize("text", list(NOT_MAPPINGS.values()), ids=list(NOT_MAPPINGS))
def test_api_refuses_to_change_or_list_a_file_that_is_no_mapping(kbs, text, name):
    path = _break("config.yaml", kbs[0], text)

    response = _call(TestClient(create_app(), base_url="http://localhost"), name)

    assert response.status_code == 500
    assert response.json()["detail"] == "Cannot read config.yaml: " + NO_MAPPING
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("text", list(NOT_MAPPINGS.values()), ids=list(NOT_MAPPINGS))
def test_source_list_ends_with_one_line_for_a_file_that_is_no_mapping(kbs, text):
    path = _break("config.yaml", kbs[0], text)

    result = CliRunner().invoke(cli, ["--kb-dir", str(kbs[0]), "source", "list"])

    _assert_one_line(result, path, NO_MAPPING)
