"""Serve path-validated viewable artifacts (output/**.html) for the Workbench.

A read-only sibling of ``api_graph.py``: an APIRouter so ``api.py`` stays under
the per-file line gate (``tests/test_file_size.py``). The path guard shares
the resolve + containment check used by the ``read_file`` tool
(``read_kb_file`` in ``openkb/agent/tools.py``), but narrows the servable
prefix to ``output/`` only — the sole consumer is conversationally-created
artifacts (written via ``write_file``, itself gated to ``output/``) — and
further narrows to viewable HTML so those loose ``output/**.html`` artifacts
open in the docked sandboxed iframe. ``wiki/`` and ``skills/`` are never
servable here: ``skills/`` can hold third-party skill bodies and must not
get a browser-executable HTML sink.
"""

from __future__ import annotations

import codecs
import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from openkb.api_helpers import _resolve_kb, require_bearer_token
from openkb.shown_value import shown

output_router = APIRouter()

_VIEWABLE_SUFFIXES = (".html", ".htm")

# Artifact HTML is model output, and a document can carry instructions for the
# model. The page may use what is inside it and nothing from the network (#804).
_POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; "
    "connect-src 'none'; base-uri 'none'; form-action 'none'"
)

# ``sandbox`` without ``allow-same-origin`` gives the document an opaque origin,
# so its scripts cannot reach the app's storage even when the response is opened
# directly (#236). ``Connection-Allowlist`` with an empty list (Chrome 152 and later)
# stops what no policy covers: ``preconnect`` and ``dns-prefetch`` hints, and WebRTC
# in every frame of the page.
ARTIFACT_HEADERS = {
    "Content-Security-Policy": f"sandbox allow-scripts; {_POLICY}; frame-src blob:",
    "Connection-Allowlist": "()",
    "X-Content-Type-Options": "nosniff",
}

# The web interface shows a ``blob:`` copy, which has no headers, so the policy
# is also the first thing in the page. The page cannot get in front of it: its own
# doctype comes too late and is ignored, its ``<html>`` and ``<head>`` still count.
# No policy covers WebRTC, so its constructors are removed. A frame with ``srcdoc``
# inside a copy still has them: only the header above can forbid that.
_PREFIX = f"""<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="{_POLICY}">
<script>for (const name of ["RTCPeerConnection", "webkitRTCPeerConnection"])
  Object.defineProperty(window, name, {{ value: undefined }})</script>
"""

_FRAME = """<!DOCTYPE html><meta charset="utf-8">
<iframe sandbox="allow-scripts" allow="fullscreen"
 style="position:fixed;inset:0;width:100%;height:100%;border:0"></iframe>
<script>const frame = document.querySelector("iframe")
frame.onload = () => frame.focus()
const page = new Blob([PAGE], { type: "text/html;charset=utf-8" })
frame.src = URL.createObjectURL(page) + location.hash</script>
"""


def artifact_response(html: bytes, request: Request) -> HTMLResponse:
    """Answer with HTML that a model wrote, with the policy in header and page.

    No policy stops a page from sending its own tab to another address, with
    what it read in it. A frame can be held, so a browser that opens the address
    itself (it asks for ``text/html``; ``fetch`` does not) gets the page in one.
    """
    content = _PREFIX.encode() + html.removeprefix(codecs.BOM_UTF8)
    if "text/html" in request.headers.get("accept", ""):
        page = json.dumps(content.decode("utf-8", "replace")).replace("<", "\\u003c")
        content = _FRAME.replace("PAGE", page).encode()
    return HTMLResponse(content=content, headers={**ARTIFACT_HEADERS, "Vary": "Accept"})


async def artifact_file(path: str | Path, request: Request) -> HTMLResponse:
    """:func:`artifact_response` for a file; the caller has checked the path."""
    return artifact_response(await run_in_threadpool(Path(path).read_bytes), request)


@output_router.get("/api/v1/output")
async def output_file_endpoint(
    request: Request,
    kb: str = Query(...),
    path: str = Query(..., min_length=1),
    _: None = Depends(require_bearer_token),
) -> HTMLResponse:
    kb_dir = _resolve_kb(kb)
    root = kb_dir.resolve()
    full = (root / path).resolve()
    if not full.is_relative_to(root):
        raise HTTPException(status_code=400, detail="Invalid output path.")
    rel = full.relative_to(root)
    if not rel.parts or rel.parts[0] != "output":
        raise HTTPException(status_code=400, detail="Path must be under output/.")
    if rel.suffix.lower() not in _VIEWABLE_SUFFIXES:
        raise HTTPException(status_code=400, detail="Only viewable HTML artifacts are served.")
    if not full.is_file():
        raise HTTPException(status_code=404, detail=f"Artifact not found: {shown(path)}")
    return await artifact_file(full, request)
