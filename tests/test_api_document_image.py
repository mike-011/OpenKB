"""The pictures of documents over the REST API (#583).

``GET /api/v1/document/image`` gives out raster pictures below
``wiki/sources/images/`` and nothing else.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

PNG = b"\x89PNG\r\n\x1a\nfake"
AUTH = {"Authorization": "Bearer secret"}


@pytest.fixture
def images(monkeypatch, kb_dir):
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    folder = kb_dir / "wiki" / "sources" / "images"
    (folder / "doc").mkdir(parents=True)
    return folder


def _get(path: str, headers: dict[str, str] = AUTH):
    client = TestClient(create_app(), base_url="http://localhost")
    return client.get(
        "/api/v1/document/image", params={"kb": "test-kb", "path": path}, headers=headers
    )


@pytest.mark.parametrize(
    ("name", "media_type"),
    [
        ("p1.png", "image/png"),
        ("p1.JPG", "image/jpeg"),
        ("p1.jpeg", "image/jpeg"),
        ("p1.gif", "image/gif"),
        ("p1.webp", "image/webp"),
        ("p1.bmp", "image/bmp"),
        ("Схема їжака (2).png", "image/png"),
    ],
)
def test_raster_picture_is_served(images, name, media_type):
    (images / "doc" / name).write_bytes(PNG)

    resp = _get(f"sources/images/doc/{name}")

    assert resp.status_code == 200
    assert resp.content == PNG
    assert resp.headers["content-type"] == media_type
    assert resp.headers["x-content-type-options"] == "nosniff"
    # A replaced document writes its new pictures under the old names.
    assert resp.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("name", ["a.svg", "a.html", "a.md", "a.json", "a", "a.png.svg"])
def test_other_files_of_the_picture_folder_are_refused(images, name):
    (images / "doc" / name).write_text("<svg/>", encoding="utf-8")

    assert _get(f"sources/images/doc/{name}").status_code == 400


def test_pictures_outside_the_picture_folder_are_refused(images, kb_dir):
    (kb_dir / "wiki" / "sources" / "out.png").write_bytes(PNG)
    (kb_dir / "raw" / "out.png").write_bytes(PNG)
    (images / "doc" / "link.png").symlink_to(kb_dir / "raw" / "out.png")

    for path in (
        "sources/out.png",
        "sources/images/../out.png",
        "../raw/out.png",
        str(kb_dir / "raw" / "out.png"),
        "sources/images/doc/link.png",
    ):
        assert _get(path).status_code == 400, path


def test_missing_and_impossible_pictures(images):
    (images / "folder.png").mkdir()

    assert _get("sources/images/doc/none.png").status_code == 404
    assert _get("sources/images/folder.png").status_code == 404
    assert _get("sources/images/doc/a\0.png").status_code == 400
    assert _get(f"sources/images/{'a' * 5000}.png").status_code in (400, 404)


def test_token_is_required(images):
    (images / "doc" / "p1.png").write_bytes(PNG)

    assert _get("sources/images/doc/p1.png", headers={}).status_code == 401
