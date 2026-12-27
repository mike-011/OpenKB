"""Image extraction and copy utilities for the OpenKB converter pipeline."""

from __future__ import annotations

import base64
import itertools
import logging
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pymupdf

logger = logging.getLogger(__name__)

# Matches: ![alt](data:image/ext;base64,DATA)
_BASE64_RE = re.compile(r"!\[([^\]]*)\]\(data:image/([^;]+);base64,([^)]+)\)")

# Matches: ![alt](relative/path) — excludes http(s):// and data: URIs
_RELATIVE_RE = re.compile(r"!\[([^\]]*)\]\((?!https?://|data:)([^)]+)\)")


# Minimum pixel dimension — skip icons, bullets, and tiny artifacts
_MIN_IMAGE_DIM = 32

# Letters joined into one character (U+FB01 for "fi") come out as plain letters,
# otherwise a search does not find the word.
_TEXT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_LIGATURES


def md_image_ref(alt: str, doc_name: str, filename: str) -> str:
    """Markdown image reference as written into ``wiki/sources/<doc>.md``.

    Note-relative (``images/{doc}/{file}``): source pages live directly in
    ``wiki/sources/``, so this resolves in every renderer that resolves links
    relative to the containing file (Obsidian, GitHub, VS Code). Internal
    metadata (the per-page JSON of long docs) keeps wiki-root-relative
    ``sources/images/...`` paths instead — those are consumed by tools that
    resolve against the wiki root, not rendered from a note.
    """
    return f"![{alt}](images/{doc_name}/{filename})"


def _read_pdf(pdf_path: Path, images_dir: Path) -> Iterator[Iterator[tuple[str, str]]]:
    """Yield the pages of a PDF, each as ``("text", text)`` and ``("image", filename)``.

    The parts come in reading order. Pictures are saved to *images_dir* as PNG;
    icons and pictures that cannot be read are left out.
    """
    images_dir.mkdir(parents=True, exist_ok=True)
    saved = itertools.count(1)

    def parts(page: pymupdf.Page, page_num: int) -> Iterator[tuple[str, str]]:
        for block in page.get_text("dict", flags=_TEXT_FLAGS)["blocks"]:
            if block["type"] == 0:
                lines = ("".join(s["text"] for s in line["spans"]) for line in block["lines"])
                yield "text", "\n".join(lines)
            elif block["type"] == 1 and block.get("image"):
                if min(block.get("width", 0), block.get("height", 0)) < _MIN_IMAGE_DIM:
                    continue
                try:
                    pix = pymupdf.Pixmap(block["image"])
                    if pix.n > 4:
                        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                    filename = f"p{page_num}_img{next(saved)}.png"
                    (images_dir / filename).write_bytes(pix.tobytes("png"))
                except Exception:
                    logger.warning("Failed to save image block on page %d", page_num)
                    continue
                yield "image", filename

    with pymupdf.open(str(pdf_path)) as doc:
        for page_num, page in enumerate(doc, 1):
            yield parts(page, page_num)


def convert_pdf_to_pages(pdf_path: Path, doc_name: str, images_dir: Path) -> list[dict]:
    """Convert a PDF to per-page dicts with text content and images.

    Each dict has ``{"page": int, "content": str, "images": [{"path": str}]}``.
    Images are saved to *images_dir* and referenced with wiki-root-relative
    ``sources/images/...`` paths — these pages land in ``sources/<doc>.json``
    (never rendered from a note), and both ``get_wiki_page_content`` and
    ``read_wiki_image`` resolve them against the wiki root.
    """
    pages: list[dict] = []
    for page_num, parts in enumerate(_read_pdf(pdf_path, images_dir), 1):
        content: list[str] = []
        images: list[dict] = []
        for kind, value in parts:
            if kind == "image":
                path = f"sources/images/{doc_name}/{value}"
                images.append({"path": path})
                value = f"\n![image]({path})\n"
            content.append(value)
        pages.append({"page": page_num, "content": "\n".join(content), "images": images})
    return pages


def convert_pdf_with_images(pdf_path: Path, doc_name: str, images_dir: Path) -> str:
    """Convert a PDF to markdown with the images inline, in reading order.

    Images are saved to *images_dir* and linked relative to the note
    (``![image](images/{doc_name}/...)``).
    """
    content: list[str] = []
    for parts in _read_pdf(pdf_path, images_dir):
        content.append("\n\n")
        for kind, value in parts:
            if kind == "image":
                value = f"\n{md_image_ref('image', doc_name, value)}\n"
            content.append(value)
    return "\n".join(content)


def extract_base64_images(markdown: str, doc_name: str, images_dir: Path) -> str:
    """Decode base64-embedded images, save to disk, and rewrite markdown links.

    For each ``![alt](data:image/ext;base64,DATA)`` match:
    - Decode base64 bytes → save to ``images_dir/img_NNN.ext``
    - Replace the link with ``![alt](images/{doc_name}/img_NNN.ext)``
    - On decode failure: log a warning and leave the original text unchanged.
    """
    counter = 0
    result = markdown

    for match in _BASE64_RE.finditer(markdown):
        alt, ext, b64_data = match.group(1), match.group(2), match.group(3)
        try:
            image_bytes = base64.b64decode(b64_data, validate=True)
        except Exception:
            logger.warning(
                "Failed to decode base64 image (alt=%r, ext=%r); leaving original.",
                alt,
                ext,
            )
            continue

        counter += 1
        filename = f"img_{counter:03d}.{ext}"
        dest = images_dir / filename
        images_dir.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(image_bytes)

        new_ref = md_image_ref(alt, doc_name, filename)
        result = result.replace(match.group(0), new_ref, 1)

    return result


def copy_relative_images(markdown: str, source_dir: Path, doc_name: str, images_dir: Path) -> str:
    """Copy locally-referenced images into the KB images directory and rewrite links.

    For each ``![alt](relative/path)`` match (skipping http/https and data URIs):
    - Resolve path relative to ``source_dir``
    - Copy to ``images_dir/{filename}``
    - Replace link with ``![alt](images/{doc_name}/{filename})``
    - Missing source file: log a warning and leave the original text unchanged.
    """
    result = markdown
    # Track the destination chosen for each already-copied source so the same
    # image referenced twice isn't duplicated, plus the set of taken names so
    # two *different* sources that share a basename (e.g. ``a/logo.png`` and
    # ``b/logo.png``) don't overwrite each other and collapse both links onto a
    # single image.
    assigned: dict[Path, str] = {}
    taken: set[str] = set()

    for match in _RELATIVE_RE.finditer(markdown):
        alt, rel_path = match.group(1), match.group(2)
        src = (source_dir / rel_path).resolve()
        if not src.is_relative_to(source_dir.resolve()):
            logger.warning("Image path escapes source dir: %s; skipping.", rel_path)
            continue
        if not src.exists():
            logger.warning("Relative image not found: %s; leaving original link.", src)
            continue

        filename = assigned.get(src)
        if filename is None:
            filename = src.name
            n = 1
            while filename in taken:
                filename = f"{src.stem}_{n}{src.suffix}"
                n += 1
            assigned[src] = filename
            taken.add(filename)
            images_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, images_dir / filename)

        new_ref = md_image_ref(alt, doc_name, filename)
        result = result.replace(match.group(0), new_ref, 1)

    return result
