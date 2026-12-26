"""Links to pictures that are no longer in the wiki (#685).

A model can copy the picture links of a document into a concept or entity page.
An update removes the pictures the new version lacks (#675), but it rewrites
only the pages the model names. Lint reports the links that are left.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest

from openkb.cli import add_single_file
from openkb.lint import run_structural_lint

PICTURE = "![image](images/report/p2_img2.png)"


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return kb


def _write_pdf(path: Path, pictures: int, shade: int) -> None:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 64, 64), False)
    pix.clear_with(shade)
    with pymupdf.open() as doc:
        for number in range(1, 4):
            page = doc.new_page()
            page.insert_text((72, 72), f"shade {shade} page {number}")
            if number <= pictures:
                page.insert_image(pymupdf.Rect(100, 100, 300, 300), pixmap=pix)
        doc.save(str(path))


class FakeModel:
    """Plans one concept and one entity once, and copies the pictures it sees."""

    def __init__(self) -> None:
        self.plans = [
            {
                "concepts": {"create": [{"name": "shade", "title": "Shade"}]},
                "entities": {"create": [{"name": "acme", "title": "Acme", "type": "organization"}]},
            },
            {"concepts": {"related": ["shade"]}, "entities": {}},
        ]

    def __call__(self, model, messages, step_name, *args, **kwargs) -> str:
        if step_name == "concepts-plan":
            return json.dumps(self.plans.pop(0))
        pictures = re.findall(r"!\[image\]\(images/[^)]+\)", json.dumps(messages))
        content = "\n\n".join(["About shades.", *dict.fromkeys(pictures)])
        return json.dumps({"description": "Shades.", "type": "organization", "content": content})

    async def answer_async(self, *args, **kwargs) -> str:
        return self(*args, **kwargs)


def _pictures_section(kb: Path) -> str:
    report = run_structural_lint(kb)
    assert "### Missing Pictures" in report
    return report.split("### Missing Pictures")[1].split("###")[0]


def test_lint_reports_the_pictures_an_update_removed(tmp_path):
    kb = _kb(tmp_path)
    pdf = tmp_path / "report.pdf"
    model = FakeModel()
    with (
        patch("openkb.agent.compiler._llm_call", side_effect=model),
        patch("openkb.agent.compiler._llm_call_async", side_effect=model.answer_async),
        patch("openkb.cli._setup_llm_key"),
    ):
        _write_pdf(pdf, pictures=2, shade=60)
        assert add_single_file(pdf, kb) == "added"
        pages = [kb / "wiki" / "concepts" / "shade.md", kb / "wiki" / "entities" / "acme.md"]
        assert all(PICTURE in page.read_text(encoding="utf-8") for page in pages)
        assert "No missing pictures" in _pictures_section(kb)

        _write_pdf(pdf, pictures=1, shade=200)
        assert add_single_file(pdf, kb) == "added"

    # The update leaves the link in both pages, and the picture is gone.
    assert all(PICTURE in page.read_text(encoding="utf-8") for page in pages)
    assert not (kb / "wiki" / "sources" / "images" / "report" / "p2_img2.png").exists()
    section = _pictures_section(kb)
    assert section.startswith(" (2)")
    assert "- Missing picture images/report/p2_img2.png in concepts/shade.md" in section
    assert "- Missing picture images/report/p2_img2.png in entities/acme.md" in section


@pytest.mark.parametrize(
    "link",
    [
        "![a](images/report/p1.png)",
        "![a](../sources/images/report/p1.png)",
        "![a](sources/images/report/p1.png)",
        "![a](<images/report/p1.png>)",
        '![a](images/report/p1.png "Title")',
        "![a](images/report/two%20words.png)",
        "![a](images/mine.png)",
        "![a](https://example.com/images/report/p9.png)",
        "[no picture](images/report/p9.png)",
    ],
)
def test_links_that_work_are_not_reported(tmp_path, link):
    kb = _kb(tmp_path)
    images = kb / "wiki" / "sources" / "images" / "report"
    images.mkdir(parents=True)
    (images / "p1.png").write_bytes(b"x")
    (images / "two words.png").write_bytes(b"x")
    (kb / "wiki" / "concepts" / "images").mkdir()
    (kb / "wiki" / "concepts" / "images" / "mine.png").write_bytes(b"x")
    (kb / "wiki" / "concepts" / "shade.md").write_text(f"See {link}.\n", encoding="utf-8")
    assert _pictures_section(kb).startswith(" (0)")


@pytest.mark.parametrize("folder", ["", "../sources/", "sources/"])
def test_a_missing_picture_is_reported_once_per_page(tmp_path, folder):
    kb = _kb(tmp_path)
    link = f"![a]({folder}images/report/p9.png)"
    (kb / "wiki" / "concepts" / "shade.md").write_text(f"{link}\n\n{link}\n", encoding="utf-8")
    section = _pictures_section(kb)
    assert section.startswith(" (1)")
    assert "- Missing picture images/report/p9.png in concepts/shade.md" in section
