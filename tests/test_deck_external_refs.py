"""The self-contained check finds everything that loads from the network (#755).

Every form below was opened in headless Chromium against a local server: those
in ``LOADS`` called it, those in ``HARMLESS`` did not.
"""

from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from openkb.agent.skill_runner import SkillRunResult
from openkb.deck.creator import run_deck_create
from openkb.deck.external_refs import with_network_policy
from openkb.deck.validator import validate_deck

U = "https://foreign.example/x"
EXAMPLE_DECK = Path(__file__).parent.parent / "examples" / "slides" / "attention-intro.html"

_NESTED = base64.b64encode(f"<img src={U}>".encode()).decode()

LOADS = {
    # the forms of the ticket
    "css import url": f"<style>@import url('{U}')</style>",
    "css url": f"<style>body{{background:url({U})}}</style>",
    "upper-case scheme": '<script src="HTTPS://foreign.example/x"></script>',
    "srcset": f'<img srcset="{U} 1x">',
    "iframe": f'<iframe src="{U}"></iframe>',
    "video": f'<video src="{U}"></video>',
    "poster": f'<video poster="{U}"></video>',
    "object": f'<object data="{U}"></object>',
    "svg image": f'<svg><image href="{U}"/></svg>',
    "refresh": f'<meta http-equiv="refresh" content="0;url={U}">',
    # reported before
    "img": f'<img src="{U}">',
    "link": f'<link rel="stylesheet" href="{U}">',
    "protocol-relative": '<img src="//foreign.example/x">',
    # other ways to write a URL
    "space and newline": '<img src=" \nhtt\tps://foreign.example/x">',
    "backslashes": '<img src="https:\\\\foreign.example/x">',
    "one slash": '<img src="https:/foreign.example/x">',
    "entity": '<img src="&#104;ttps://foreign.example/x">',
    "first of two attributes": f'<img src="{U}" src="data:,">',
    "file on a network share": '<img src="file://foreign.example/x">',
    "base": f'<base href="{U}"><img src="a.png">',
    # other places
    "second srcset item": f'<img srcset="data:image/gif;base64,R0lG 1x, {U} 2x">',
    "srcset with a comma": f'<img srcset="{U}, a.png 3x">',
    "picture": f'<picture><source srcset="{U}"><img></picture>',
    "embed": f'<embed src="{U}">',
    "audio": f'<audio src="{U}"></audio>',
    "input": f'<input type="image" src="{U}">',
    "background": f'<table background="{U}"></table>',
    "preload set": f'<link rel="preload" as="image" imagesrcset="{U}">',
    "svg xlink": f'<svg><image xlink:href="{U}"/></svg>',
    "svg set": f'<svg><image><set attributeName="href" to="{U}"/></image></svg>',
    "svg animate": f'<svg><image><animate attributeName="href" values="#a;{U}"/></image></svg>',
    "svg mask": f'<svg><rect mask="url({U}#a)"/></svg>',
    "refresh without url": f'<meta http-equiv="REFRESH" content="0; {U}">',
    # CSS
    "css import string": f'<style>@IMPORT "{U}";</style>',
    "css import at the end": f'<style>@import "{U}</style>',
    "css quoted url": f"<style>b{{background:URL(\n '{U}' )}}</style>",
    "css escaped url": r"<style>b{background:url(\68 ttps://foreign.example/x)}</style>",
    "css escaped name": f"<style>b{{background:u\\72 l({U})}}</style>",
    "css image-set": f"<style>b{{background:image-set('{U}' 1x)}}</style>",
    "css font": f"<style>@font-face{{font-family:q;src:url({U})}}</style>",
    "css after a broken string": f"<style>a{{b:\"'\n}} b{{background:url({U})}}</style>",
    "css between comments": f'<style>/* " */ b{{background:url({U})}} /* " */</style>',
    "style attribute": f"<p style=\"background:url('{U}')\">x</p>",
    # a page inside the page
    "srcdoc": f"<iframe srcdoc=\"<img src='{U}'>\"></iframe>",
    "page in data": f"<iframe src=\"data:text/html,<img src='{U}'>\"></iframe>",
    "page in base64": f'<iframe src="data:text/html;base64,{_NESTED}"></iframe>',
    "css in data": f'<link rel="stylesheet" href="data:text/css,@import \'{U}\'">',
    # text for the parser, elements for a browser
    "img in svg style": f"<svg><style><img src={U}></style></svg>",
    "img in svg title": f"<svg><title><img src={U}></title></svg>",
    "entity in svg style": "<svg><style>@import url(&#104;ttps://foreign.example/x)</style></svg>",
    "short comment": f'<!--><img src="{U}">-->',
    "comment with a bang": f'<!-- a --!><img src="{U}">-->',
    "cdata": f'<![CDATA[><img src="{U}">]]>',
    # scripts, as far as the text shows it
    "fetch": f"<script>fetch('{U}')</script>",
    "script image": f"<script>new Image().src = '{U}'</script>",
    "script import": f"<script type=module>import {{a}} from '{U}'</script>",
}

HARMLESS = {
    "link to click": f'<a href="{U}">source</a>',
    "svg names": "<svg xmlns='http://www.w3.org/2000/svg' xmlns:xlink='http://www.w3.org/1999/xlink'>"
    "<use xlink:href='#a'/><rect fill='url(#g)'/></svg>",
    "css namespace": "<style>@namespace svg url(http://www.w3.org/2000/svg);</style>",
    "css text": "<style>a[href^='http://']{color:red} p::after{content:'see https://e.example'}"
    " /* url(https://e.example) */</style>",
    "shown code": '<p>&lt;img src="https://e.example/a.png"&gt; and url(https://e.example)</p>',
    "comment": f'<!-- <img src="{U}"> -->',
    "data images": "<img src='data:image/gif;base64,R0lG'>"
    "<img srcset='data:image/gif;base64,R0lG 1x, data:image/gif;base64,R0lG 2x'>",
    "data svg in css": '<style>b{background:url("data:image/svg+xml,%3Csvg '
    "xmlns='http://www.w3.org/2000/svg'%3E%3C/svg%3E\")}</style>",
    "data font": "<style>@font-face{font-family:q;src:local('Inter'),"
    "url(data:font/woff2;base64,AAAA) format('woff2')}</style>",
    "page facts": f'<meta property="og:image" content="{U}"><q cite="{U}">x</q>',
    "script names": "<script>document.createElementNS('http://www.w3.org/2000/svg','svg');"
    "const home = 'https://e.example'; location.hash = '#2'</script>",
    "file beside the deck": '<img src="a/b.png">',
}


def _deck(tmp_path: Path, extra: str) -> Path:
    slides = '<section class="slide"><h1>x</h1></section>' * 8
    html = f"<!doctype html><html><body>{slides}{extra}</body></html>"
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("name", LOADS)
def test_deck_that_loads_from_the_network_is_refused(tmp_path: Path, name: str):
    errors = validate_deck(_deck(tmp_path, LOADS[name])).errors
    assert len(errors) == 1
    assert "not self-contained" in errors[0]


@pytest.mark.parametrize("name", HARMLESS)
def test_deck_that_loads_nothing_passes(tmp_path: Path, name: str):
    assert validate_deck(_deck(tmp_path, HARMLESS[name])).errors == []


def test_generated_example_deck_passes(tmp_path: Path):
    text = EXAMPLE_DECK.read_text(encoding="utf-8")
    for html in (text, with_network_policy(text)):
        (tmp_path / "index.html").write_text(html, encoding="utf-8")
        assert validate_deck(tmp_path).errors == []


# ─── the policy inside the file ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "start",
    [
        "<!doctype html>",
        "\ufeff\n<!DOCTYPE html>",
        "<!-- by a model --><!doctype html>",
        "<?xml version='1.0'?><!doctype html>",
        "",
        "<!--><img src=x>--><!doctype html>",  # a browser sees the picture first
    ],
)
def test_policy_is_the_first_element(start: str):
    html = f'{start}<html lang="en"><head><script>1</script></head></html>'
    sealed = with_network_policy(html)

    before, _, after = sealed.partition('<meta http-equiv="Content-Security-Policy"')
    assert before == (start if "<img" not in start else "")
    assert "default-src 'none'" in after
    assert with_network_policy(sealed) == sealed


def test_policy_text_elsewhere_in_the_page_does_not_count():
    policy = with_network_policy("")
    assert with_network_policy(f"<!doctype html><p>{policy}").count(policy) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("critique", [False, True])
async def test_new_deck_carries_the_policy(tmp_path: Path, critique: bool):
    index = tmp_path / "output" / "decks" / "dk" / "index.html"

    async def fake_skill(**kwargs):
        index.write_text("<!doctype html><html>deck</html>", encoding="utf-8")
        return SkillRunResult(skill_name=kwargs["skill_name"], output_path=index.resolve())

    with patch("openkb.deck.creator.run_skill", new=AsyncMock(side_effect=fake_skill)):
        await run_deck_create(
            kb_dir=tmp_path, deck_name="dk", intent="i", model="m", critique=critique
        )

    text = index.read_text(encoding="utf-8")
    assert text.startswith('<!doctype html><meta http-equiv="Content-Security-Policy"')
    assert text.endswith("<html>deck</html>")
