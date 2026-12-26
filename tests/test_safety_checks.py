"""One test for each safety check that no test noticed (#788).

Each test fails when its check is removed from the product code.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import socket
import threading

import litellm
import pytest

from openkb import context_length, url_ingest
from openkb.agent.tools import list_wiki_files
from openkb.debug_log import per_file_debug_log
from openkb.envfile import merge_env_file
from openkb.skill.tools import write_skill_file


def test_the_debug_log_of_an_add_hides_a_key_in_an_error_text(tmp_path):
    fake_key = "sk-test-0000000000000000"

    with per_file_debug_log(tmp_path, tmp_path / "paper.pdf", enabled=True) as log_path:
        logging.getLogger("openkb.agent.compiler").debug(
            "the server answered: %s", f"401, Authorization: Bearer {fake_key}"
        )

    text = log_path.read_text(encoding="utf-8")
    assert "the server answered" in text
    assert fake_key not in text


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")
def test_saving_a_key_closes_an_env_file_that_others_can_read(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=1\n", encoding="utf-8")
    env.chmod(0o644)

    merge_env_file(env, {"LLM_API_KEY": "test-value"})

    assert env.stat().st_mode & 0o777 == 0o600
    assert env.read_text(encoding="utf-8") == "OTHER=1\nLLM_API_KEY=test-value\n"


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_the_skill_writer_does_not_follow_a_link_out_of_the_skill(tmp_path, kind):
    skill = tmp_path / "skill"
    outside = tmp_path / "outside"
    skill.mkdir()
    outside.mkdir()
    victim = outside / "notes.md"
    victim.write_text("keep", encoding="utf-8")
    try:
        if kind == "file":
            (skill / "link.md").symlink_to(victim)
            path = "link.md"
        else:
            (skill / "linked").symlink_to(outside, target_is_directory=True)
            path = "linked/notes.md"
    except OSError:
        pytest.skip("this system does not allow symbolic links")

    write_skill_file(path, "overwritten", str(skill))

    assert victim.read_text(encoding="utf-8") == "keep"


def test_adding_a_web_address_gives_up_when_the_server_does_not_answer(tmp_path, monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(url_ingest, "_TIMEOUT_SECONDS", 0.5)
    # A version that refuses local addresses must accept this local test server.
    # It has to take the same way to the server as for a public address.
    monkeypatch.delenv("OPENKB_ALLOW_PRIVATE_URLS", raising=False)
    if importlib.util.find_spec("openkb.url_guard"):
        url_guard = importlib.import_module("openkb.url_guard")
        monkeypatch.setattr(url_guard, "_is_public", lambda address: True)
        # The common test setup replaces the guarded download. Put it back.
        monkeypatch.setattr(url_ingest, "open_url", url_guard.open_url)
    saved: list = []

    # A listening socket that is never read: connecting works, no answer comes.
    server = socket.create_server(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{server.getsockname()[1]}/paper.pdf"
    download = threading.Thread(
        target=lambda: saved.append(url_ingest.fetch_url_to_raw(url, tmp_path)), daemon=True
    )
    try:
        download.start()
        download.join(timeout=20)
        gave_up = not download.is_alive()
    finally:
        server.close()  # ends a download that still waits

    assert gave_up, "the download has no time limit"
    assert saved == [None]


def test_a_request_that_leaves_no_room_for_the_answer_is_refused():
    model = "gpt-4o-mini"
    messages = [{"role": "user", "content": "word " * 5000}]
    tokens = litellm.token_counter(model=model, messages=messages)
    # The request alone fits, with a small margin. The answer does not.
    full = int(tokens * 1.1) + 200

    context_length.set_context_length(full)
    try:
        with pytest.raises(litellm.ContextWindowExceededError):
            context_length.ensure_fits(model, messages)
        context_length.set_context_length(full * 2)
        context_length.ensure_fits(model, messages)
    finally:
        context_length.set_context_length(None)


@pytest.mark.parametrize("way", ["relative", "absolute"])
def test_the_folder_listing_tool_does_not_leave_the_wiki(tmp_path, way):
    wiki = tmp_path / "wiki"
    private = tmp_path / "private"
    wiki.mkdir()
    private.mkdir()
    (private / "diary.md").write_text("secret", encoding="utf-8")
    directory = "../private" if way == "relative" else str(private)

    listing = list_wiki_files(directory, str(wiki))

    assert "diary.md" not in listing
    assert "Access denied" in listing
