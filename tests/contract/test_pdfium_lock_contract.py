"""The real PageIndex reads a PDF first and asks the model after that (#911).

``openkb/indexer.py`` holds PDFium until LiteLLM reports the first request.
The test indexes several PDFs at once with the real PageIndex and LiteLLM,
and a small local server in place of the model.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pageindex.flash.api as flash
import pymupdf
import pypdfium2
import pytest

from openkb import indexer, library_lock
from openkb.config import LlmCredentialBundle

pytestmark = pytest.mark.contract

DOCUMENTS = 3


def _write_pdf(path) -> None:
    with pymupdf.open() as doc:
        for number in range(1, 5):
            page = doc.new_page()
            page.insert_text((72, 80), f"{number} Chapter {number}", fontsize=20)
            for line in range(45):
                text = f"Line {line} of chapter {number} has some words to read and to sum up."
                page.insert_text((72, 110 + line * 14), text, fontsize=10)
        doc.save(path)


@pytest.fixture
def model():
    """A model server; ``together`` is set once all documents ask it at the same time."""
    waiting = threading.Barrier(DOCUMENTS)
    together = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            if not together.is_set():
                try:
                    waiting.wait(timeout=20)
                    together.set()
                except threading.BrokenBarrierError:
                    pass
            message = {"role": "assistant", "content": "A short summary."}
            answer = {
                "id": "1",
                "object": "chat.completion",
                "created": 1,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1", together
    server.shutdown()
    server.server_close()


def test_pdfium_is_held_while_pageindex_reads_and_free_while_the_model_works(
    tmp_path, monkeypatch, model
):
    url, together = model
    opened: list[bool] = []
    real_init = pypdfium2.PdfDocument.__init__

    def init(self, *args, **kwargs) -> None:
        opened.append(library_lock._pdfium.locked())
        real_init(self, *args, **kwargs)

    inside = threading.Lock()
    overlaps: list[str] = []
    real_extract = flash.extract_toc

    def extract_toc(*args, **kwargs):
        if not inside.acquire(blocking=False):
            overlaps.append("extract_toc")
            raise AssertionError("two threads in PDFium at once")
        try:
            return real_extract(*args, **kwargs)
        finally:
            inside.release()

    monkeypatch.setattr(pypdfium2.PdfDocument, "__init__", init)
    monkeypatch.setattr(flash, "extract_toc", extract_toc)
    monkeypatch.setattr(indexer, "_check_model", lambda *_args: None)
    monkeypatch.setattr(indexer, "_local_modes", lambda _pdf: ("flash",))
    monkeypatch.setattr(
        indexer, "resolve_effective_config", lambda _kb: ({"model": "openai/m"}, {})
    )
    monkeypatch.setattr(
        indexer, "resolve_credential_bundle", lambda _kb: LlmCredentialBundle("k", base_url=url)
    )

    def index(number: int) -> int:
        kb_dir = tmp_path / str(number)
        kb_dir.mkdir()
        return len(indexer._index_locally(pdfs[number], kb_dir)[1]["structure"])

    pdfs = [tmp_path / f"{number}.pdf" for number in range(DOCUMENTS)]
    for pdf in pdfs:
        _write_pdf(pdf)
    with ThreadPoolExecutor(DOCUMENTS) as pool:
        sections = list(pool.map(index, range(DOCUMENTS)))

    assert all(sections)
    assert overlaps == []
    assert opened and all(opened)
    assert together.is_set(), "the documents did not ask the model at the same time"
