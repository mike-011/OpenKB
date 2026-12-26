"""The graph data cannot end or hide the script element around it (#762)."""

from __future__ import annotations

import json
import re

import pytest

from openkb.visualize import render_html


@pytest.mark.parametrize(
    "text", ["see <!--<script> here", "</script><b>", "<!--", "a < b", "\\u003c", "plain"]
)
def test_no_open_angle_bracket_in_the_data(text: str):
    graph = {"nodes": [{"id": "a", "description": text}], "edges": []}
    empty = {"nodes": [], "edges": []}
    page = render_html(graph)

    # Nothing but the template itself brings a "<" into the page.
    assert page.count("<") == render_html(empty).count("<")
    data = re.search(r'\{"nodes": \[\{"id": "a".*?\}\], "edges": \[\]\}', page)
    assert data and json.loads(data.group()) == graph
