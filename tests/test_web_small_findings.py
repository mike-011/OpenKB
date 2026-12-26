"""An upload with a file of an unsupported type (#586)."""

from __future__ import annotations

from tests.test_api import _auth, _client, _use_named_kb


def test_an_unsupported_file_does_not_refuse_the_others(monkeypatch, kb_dir):
    monkeypatch.setattr("openkb.cli.add_single_file", lambda *a, **k: "added")
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/add",
        data={"kb": kb, "stream": "false"},
        files=[
            ("files", ("photo.xyz", b"bad", "application/octet-stream")),
            ("files", ("notes.md", b"# Notes", "text/markdown")),
        ],
        headers=_auth(),
    )

    assert response.status_code == 200, response.text
    skipped, added = response.json()["files"]
    assert (skipped["original_name"], skipped["status"]) == ("photo.xyz", "skipped")
    assert skipped["reason_code"] == "unsupported"
    assert "not supported" in skipped["message"]
    assert added["status"] == "added"
    assert not list((kb_dir / "raw").glob("*.xyz"))
    assert not list((kb_dir / ".openkb" / "staging").glob("unsupported-*"))


def test_only_unsupported_files_are_refused(monkeypatch, kb_dir):
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/add",
        data={"kb": kb, "stream": "false"},
        files=[("files", (name, b"bad")) for name in ("a.xyz", "b.abc")],
        headers=_auth(),
    )

    assert response.status_code == 400
    assert "Unsupported file type: .xyz" in response.json()["detail"]
    assert not list((kb_dir / ".openkb" / "staging").glob("*"))
