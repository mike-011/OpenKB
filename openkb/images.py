"""Image extraction and copy utilities for the OpenKB converter pipeline."""

from __future__ import annotations

import base64
import logging
import re
import shutil
from pathlib import Path
from urllib.parse import unquote

import pymupdf

from openkb.markdown_code import indented_code

logger = logging.getLogger(__name__)

# The parts of an embedded picture: ``data:image/<type>[;params];base64,<data>``.
_DATA_HEAD = r"""data:image/(?P<{0}>[\w.+-]+)(?:;[^;,\s()<>"']+)*;base64,"""
_DATA_TOKEN = r"""[^\s()<>"']*"""
# Base64 may be wrapped over lines. A blank line ends it.
_DATA_WRAPPED = _DATA_TOKEN + r"(?:(?:[ \t]+(?:\r?\n[ \t]*)?|\r?\n[ \t]*)[A-Za-z0-9+/=%]+)*"
_TITLE = r"""(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')"""
# Code blocks and code spans. Examples in them are not pictures.
_CODE = (
    r"(?P<code>^[ \t]*(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})(?s:.*?)(?:^[ \t]*(?P=fence)|\Z)"
    r"|(?<!`)(?P<tick>`+)(?!`)[^\n]*?(?<!`)(?P=tick)(?!`))"
)
# The alt text of ![alt]. It stops at the next "![", so that many links that are
# not closed cannot make the search slow.
_ALT = r"[^\]!]*(?:!(?!\[)[^\]!]*)*"
# An HTML attribute. A quoted value stops at the next "<img", for the same reason.
_ATTR = (
    r"(?P<name>[^\s/\"'<>=]++)(?:\s*=\s*(?:"
    r"\"(?P<double>[^\"<]*(?:<(?!img)[^\"<]*)*)\""
    r"|'(?P<single>[^'<]*(?:<(?!img)[^'<]*)*)'"
    r"|(?P<plain>[^\s\"'<>`]++)))?"
)
_ATTR_RE = re.compile(_ATTR, re.IGNORECASE)
# A whole <img ...> tag. It may be split over lines. The possessive "++" and "*+"
# keep a broken tag from making the search slow.
_IMG_TAG = (
    r"""<img(?=[\s/])(?:(?:[\s/]+|(?<=["']))""" + re.sub(r"\?P<\w+>", "?:", _ATTR) + r")*+[\s/]*>"
)
# The ``src`` of a tag that holds an embedded picture.
_DATA_URI_RE = re.compile(_DATA_HEAD.format("type") + "(?P<data>.*)", re.IGNORECASE | re.DOTALL)
# Matches code, ![alt](data:...), <img src="data:..."> and ``[label]: <data:...>``.
_BASE64_RE = re.compile(
    _CODE
    + rf"|(?P<img>{_IMG_TAG})"
    + rf"|!\[(?P<alt>{_ALT})\]\(\s*(?P<open><)?"
    + _DATA_HEAD.format("type")
    + f"(?P<data>{_DATA_WRAPPED})"
    + rf"(?(open)>)(?P<title>\s+{_TITLE})?\s*\)"
    + r"|^(?P<lead>[ ]{0,3}\[(?P<label>(?!\^)[^\]\n]+)\]:[ \t]*(?:\r?\n[ \t]*)?)"
    + rf"(?:<{_DATA_HEAD.format('atype')}(?P<adata>{_DATA_WRAPPED})>"
    + rf"|{_DATA_HEAD.format('btype')}(?P<bdata>{_DATA_TOKEN}))"
    + rf"(?P<dtitle>[ \t]+{_TITLE})?[ \t]*\r?(?P<eol>\n|\Z)",
    re.MULTILINE | re.IGNORECASE,
)
# Matches code, ![alt][label], ![label][] and ![label].
_REFERENCE_USE_RE = re.compile(
    _CODE + rf"|!\[(?P<alt>{_ALT})\](?:\[(?P<label>[^\[\]]*)\]|(?![\[(]))", re.MULTILINE
)

# Matches: ![alt](path), ![alt](<path>), both with an optional title. A bare path
# may hold spaces and one pair of nested parentheses. A run of spaces is taken
# whole, so that a broken link cannot make the search slow. Embedded pictures are
# not scanned: a large one would take gigabytes of memory here.
_RELATIVE_RE = re.compile(
    rf"!\[(?P<alt>{_ALT})\]\(\s*(?!<?data:)"
    r"(?:<(?P<angle>[^<>\n]*)>|(?P<bare>(?=[^\s<])"
    r"(?:[^()\s]|\((?:[^()\n]|\([^()\n]*\))*\)|(?<![^\S\n])[^\S\n]+(?![^\S\n]))+?))"
    r"""(?P<title>\s+(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\((?:\\.|[^()\\\n])*\)))?"""
    r"\s*\)"
)

# The kinds of pictures. Only linked files with these suffixes are copied, and
# only embedded pictures of these types are saved.
_PICTURE_KINDS = "png apng jpg jpeg jfif gif svg webp bmp tif tiff avif heic heif jp2 ico emf wmf"
_PICTURE_SUFFIXES = frozenset("." + kind for kind in _PICTURE_KINDS.split())
# The file suffix for the type of an embedded picture. The type comes from the
# document, so it is never used as a suffix by itself.
_TYPE_SUFFIXES = {
    **{suffix[1:]: suffix[1:] for suffix in _PICTURE_SUFFIXES},
    "svg+xml": "svg",
    "pjpeg": "jpg",
    "x-png": "png",
    "x-ms-bmp": "bmp",
    "x-tiff": "tiff",
    "x-icon": "ico",
    "vnd.microsoft.icon": "ico",
    "x-emf": "emf",
    "x-wmf": "wmf",
}


# Minimum pixel dimension — skip icons, bullets, and tiny artifacts
_MIN_IMAGE_DIM = 32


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


def extract_pdf_images(pdf_path: Path, doc_name: str, images_dir: Path) -> dict[int, list[str]]:
    """Extract images from a PDF using pymupdf's dict-mode block iteration.

    Uses ``page.get_text("dict")`` to find image blocks (type 1) in reading
    order. Each image block is rendered via :class:`pymupdf.Pixmap` and saved
    as PNG. This captures both embedded bitmaps *and* vector-rendered figures
    that ``get_images()`` would miss.

    Returns a mapping of page_number (1-based) → list of image paths. Paths
    are wiki-root-relative (``sources/images/...``) — internal metadata for
    tools that resolve against the wiki root, not note-rendered markdown.
    """
    images_dir.mkdir(parents=True, exist_ok=True)
    page_images: dict[int, list[str]] = {}
    img_counter = 0

    with pymupdf.open(str(pdf_path)) as doc:
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            page_num = page_idx + 1

            for block in page.get_text("dict")["blocks"]:
                if block["type"] != 1:  # not an image block
                    continue

                width = block.get("width", 0)
                height = block.get("height", 0)
                if width < _MIN_IMAGE_DIM or height < _MIN_IMAGE_DIM:
                    continue

                image_bytes = block.get("image")
                if not image_bytes:
                    continue

                try:
                    pix = pymupdf.Pixmap(image_bytes)
                    if pix.n > 4:
                        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                    img_counter += 1
                    filename = f"p{page_num}_img{img_counter}.png"
                    save_path = images_dir / filename
                    pix.save(str(save_path))
                    pix = None
                except Exception:
                    logger.warning("Failed to save image block on page %d", page_num)
                    continue

                rel_path = f"sources/images/{doc_name}/{filename}"
                page_images.setdefault(page_num, []).append(rel_path)
    return page_images


def convert_pdf_to_pages(pdf_path: Path, doc_name: str, images_dir: Path) -> list[dict]:
    """Convert a PDF to per-page dicts with text content and images.

    Each dict has ``{"page": int, "content": str, "images": [{"path": str}]}``.
    Images are saved to *images_dir* and referenced with wiki-root-relative
    ``sources/images/...`` paths — these pages land in ``sources/<doc>.json``
    (never rendered from a note), and both ``get_wiki_page_content`` and
    ``read_wiki_image`` resolve them against the wiki root.
    """
    images_dir.mkdir(parents=True, exist_ok=True)
    pages: list[dict] = []
    img_counter = 0

    with pymupdf.open(str(pdf_path)) as doc:
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            page_num = page_idx + 1
            parts: list[str] = []
            page_images: list[dict] = []

            for block in page.get_text("dict")["blocks"]:
                if block["type"] == 0:  # text block
                    lines = []
                    for line in block["lines"]:
                        spans_text = "".join(span["text"] for span in line["spans"])
                        lines.append(spans_text)
                    parts.append("\n".join(lines))

                elif block["type"] == 1:  # image block
                    width = block.get("width", 0)
                    height = block.get("height", 0)
                    if width < _MIN_IMAGE_DIM or height < _MIN_IMAGE_DIM:
                        continue
                    image_bytes = block.get("image")
                    if not image_bytes:
                        continue
                    try:
                        pix = pymupdf.Pixmap(image_bytes)
                        if pix.n > 4:
                            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                        img_counter += 1
                        filename = f"p{page_num}_img{img_counter}.png"
                        (images_dir / filename).write_bytes(pix.tobytes("png"))
                        pix = None
                        img_path = f"sources/images/{doc_name}/{filename}"
                        parts.append(f"\n![image]({img_path})\n")
                        page_images.append({"path": img_path})
                    except Exception:
                        logger.warning("Failed to save image block on page %d", page_num)

            pages.append(
                {
                    "page": page_num,
                    "content": "\n".join(parts),
                    "images": page_images,
                }
            )
    return pages


def convert_pdf_with_images(pdf_path: Path, doc_name: str, images_dir: Path) -> str:
    """Convert a PDF to markdown with inline images using pymupdf dict-mode.

    Iterates blocks in reading order per page. Text blocks become text,
    image blocks are saved to disk and replaced with a note-relative
    ``![image](images/{doc_name}/...)`` link inline — preserving the
    original position in the document.

    Returns the full markdown string.
    """
    images_dir.mkdir(parents=True, exist_ok=True)
    parts: list[str] = []
    img_counter = 0

    with pymupdf.open(str(pdf_path)) as doc:
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            page_num = page_idx + 1
            parts.append("\n\n")

            for block in page.get_text("dict")["blocks"]:
                if block["type"] == 0:  # text block
                    lines = []
                    for line in block["lines"]:
                        spans_text = "".join(span["text"] for span in line["spans"])
                        lines.append(spans_text)
                    parts.append("\n".join(lines))

                elif block["type"] == 1:  # image block
                    width = block.get("width", 0)
                    height = block.get("height", 0)
                    if width < _MIN_IMAGE_DIM or height < _MIN_IMAGE_DIM:
                        continue
                    image_bytes = block.get("image")
                    if not image_bytes:
                        continue
                    try:
                        pix = pymupdf.Pixmap(image_bytes)
                        if pix.n > 4:
                            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                        img_counter += 1
                        filename = f"p{page_num}_img{img_counter}.png"
                        (images_dir / filename).write_bytes(pix.tobytes("png"))
                        pix = None
                        parts.append(f"\n{md_image_ref('image', doc_name, filename)}\n")
                    except Exception:
                        logger.warning("Failed to save image block on page %d", page_num)
    return "\n".join(parts)


def _decode_picture(data: str) -> bytes | None:
    """The bytes of a base64 payload, or ``None`` if it cannot be decoded."""
    data = "".join(unquote(data).split())
    try:
        return base64.b64decode(data + "=" * (-len(data) % 4), validate=True) or None
    except ValueError:
        return None


def _label_key(label: str) -> str:
    """A reference label as Markdown compares it."""
    return " ".join(label.split()).casefold()


def _tag_link_parts(tag: str) -> tuple[str, str, str]:
    """The ``src`` of an ``img`` tag, and its alt and title as a link writes them."""
    from html import unescape

    values: dict[str, str] = {}
    for match in _ATTR_RE.finditer(tag, len("<img")):
        value = match["double"] or match["single"] or match["plain"] or ""
        values.setdefault(match["name"].lower(), unescape(value))
    alt, title = (" ".join(values.get(name, "").split()) for name in ("alt", "title"))
    alt = alt.replace("\\", "\\\\").replace("[", "(").replace("]", ")")
    title = title.replace("\\", "\\\\").replace('"', '\\"')
    return values.get("src", "").strip(), alt, f' "{title}"' if title else ""


def extract_base64_images(markdown: str, doc_name: str, images_dir: Path) -> str:
    """Decode base64-embedded images, save to disk, and rewrite markdown links.

    Handles ``![alt](data:image/...;base64,DATA)``, the reference definition
    ``[label]: <data:image/...;base64,DATA>`` and ``<img src="data:...">``,
    which becomes a ``![alt](...)`` link. Code is left as it is, indented or not.

    - Decode base64 bytes → save to ``images_dir/img_NNN.ext``
    - Point the link or definition to ``images/{doc_name}/img_NNN.ext``
    - On decode failure, or a type not in ``_TYPE_SUFFIXES``: log a warning and
      remove the picture from the text.
    """
    counter = 0
    removed: set[str] = set()
    in_code = indented_code(markdown)

    def rewrite(match: re.Match[str]) -> str:
        nonlocal counter
        if match["code"] is not None or in_code(match.start()):
            return match[0]
        label = match["label"]
        if match["img"] is None:
            alt, title = match["alt"], match["title"] or ""
            mime = (match["type"] or match["atype"] or match["btype"]).lower()
            data = match["data"] or match["adata"] or match["bdata"] or ""
        else:
            src, alt, title = _tag_link_parts(match["img"])
            uri = _DATA_URI_RE.fullmatch(src)
            if uri is None:
                return match[0]
            mime, data = uri["type"].lower(), uri["data"]
        suffix = _TYPE_SUFFIXES.get(mime)
        image_bytes = None if suffix is None else _decode_picture(data)
        if image_bytes is None:
            logger.warning(
                "%s (%r, type %r); removed from the text.",
                "Unknown picture type" if suffix is None else "Failed to decode base64 image",
                alt if label is None else label,
                mime,
            )
            if label is not None:
                removed.add(_label_key(label))
            return ""

        counter += 1
        filename = f"img_{counter:03d}.{suffix}"
        images_dir.mkdir(parents=True, exist_ok=True)
        (images_dir / filename).write_bytes(image_bytes)

        if label is None:
            return md_image_ref(alt, doc_name, filename)[:-1] + f"{title})"
        link = f"images/{doc_name}/{filename}"
        return f"{match['lead']}{link}{match['dtitle'] or ''}{match['eol']}"

    result = _BASE64_RE.sub(rewrite, markdown)
    if not removed:
        return result

    in_result_code = indented_code(result)

    def drop_use(match: re.Match[str]) -> str:
        if match["code"] is not None or in_result_code(match.start()):
            return match[0]
        if _label_key(match["label"] or match["alt"]) in removed:
            return ""
        return match[0]

    return _REFERENCE_USE_RE.sub(drop_use, result)


def _find_linked_file(target: str, source_dir: Path) -> Path | None:
    """The file a link points to, or ``None`` if the link cannot be used.

    The path is tried as written and then percent-decoded (``my%20pic.png``).
    Only regular files inside *source_dir* are returned.
    """
    root = source_dir.resolve()
    for candidate in dict.fromkeys((target, unquote(target))):
        try:
            src = (source_dir / candidate).resolve()
            if not src.is_relative_to(root):
                logger.warning("Image path escapes source dir: %s; skipping.", target)
                return None
            if src.is_file():
                return src
        except (OSError, ValueError, RuntimeError):  # name too long, NUL byte, link loop
            continue
    logger.warning("Relative image not found: %s; leaving original link.", target)
    return None


def copy_relative_images(
    markdown: str,
    source_dir: Path,
    doc_name: str,
    images_dir: Path,
) -> str:
    """Copy locally-referenced images into the KB images directory and rewrite links.

    For each ``![alt](relative/path)`` match (skipping http/https and data URIs):
    - Resolve path relative to ``source_dir``
    - Copy to ``images_dir/{filename}``
    - Replace link with ``![alt](images/{doc_name}/{filename})``, keeping the title
    - Unusable link (missing, a folder, outside ``source_dir``): log a warning
      and leave the original text unchanged.
    - Files without a picture suffix are not copied, and their links are left.
    """
    # Track the destination chosen for each already-copied source so the same
    # image referenced twice isn't duplicated, plus the set of taken names so
    # two *different* sources that share a basename (e.g. ``a/logo.png`` and
    # ``b/logo.png``) don't overwrite each other and collapse both links onto a
    # single image.
    assigned: dict[Path, str] = {}
    taken: set[str] = set()
    in_code = indented_code(markdown)

    def rewrite(match: re.Match[str]) -> str:
        if in_code(match.start()):
            return match[0]
        angle = match["angle"]
        target = (match["bare"] if angle is None else angle).strip()
        if target.startswith(("http://", "https://", "data:")):
            return match[0]
        src = _find_linked_file(target, source_dir)
        if src is None or src.suffix.lower() not in _PICTURE_SUFFIXES:
            return match[0]

        filename = assigned.get(src)
        if filename is None:
            # These characters would break the new link.
            name = Path(re.sub(r"[\s()<>\[\]%#?\\]+", "_", src.name))
            # ``img_NNN`` belongs to the embedded images, see extract_base64_images.
            stem = re.sub(r"^(?=img_\d+$)", "file_", name.stem)
            filename = f"{stem}{name.suffix}"
            n = 1
            while filename in taken:
                filename = f"{stem}_{n}{name.suffix}"
                n += 1
            try:
                images_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, images_dir / filename)
            except OSError as exc:
                logger.warning("Failed to copy image %s: %s", target, exc)
                return match[0]
            assigned[src] = filename
            taken.add(filename)

        return md_image_ref(match["alt"], doc_name, filename)[:-1] + f"{match['title'] or ''})"

    return _RELATIVE_RE.sub(rewrite, markdown)
