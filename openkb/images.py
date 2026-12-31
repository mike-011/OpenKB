"""Image extraction and copy utilities for the OpenKB converter pipeline."""

from __future__ import annotations

import base64
import itertools
import logging
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import unquote

import pymupdf

from openkb.markdown_code import indented_code

logger = logging.getLogger(__name__)

# Rules for the patterns in this file (#892):
# - A group with a repeat, ``(?:...)*``, keeps about 160 bytes for each round, so a
#   crafted text of many million characters would take gigabytes. Give such a group a
#   limit, or repeat one character class: that keeps nothing.
# - No possessive repeats (``*+``) and no atomic groups. Python before 3.11.5 gives
#   wrong results for them, and Debian 12 has 3.11.2.

# The longest path of a file is 4096 bytes on Linux. A percent-encoded byte takes three
# characters (``%D1``), so a real link can be three times as long.
_MAX_TARGET = 3 * 4096

# The parts of an embedded picture: ``data:image/<type>[;params];base64,<data>``.
_DATA_HEAD = r"""data:image/(?P<{0}>[\w.+-]+)(?:;(?!base64,)[^;,\s()<>"']+){{0,50}};base64,"""
_DATA_TOKEN = r"""[^\s()<>"']*"""
# Base64 may be wrapped over lines. ``_BAD_WRAP_RE`` finds a blank line, which ends it.
_DATA_WRAPPED = _DATA_TOKEN + r"(?:(?=\s)[A-Za-z0-9+/=% \t\r\n]*(?<!\s))?"
_BAD_WRAP_RE = re.compile(r"\n[ \t\r]*\n|\r(?!\n)")
_TITLE = (
    r"""(?:"[^"\\\n]*(?:\\.[^"\\\n]*){0,1000}"|'[^'\\\n]*(?:\\.[^'\\\n]*){0,1000}'"""
    r"""|\([^()\\\n]*(?:\\.[^()\\\n]*){0,1000}\))"""
)
# Code blocks and code spans. Examples in them are not pictures. A code block in a quote
# ends with the quote. A backtick after a single backslash starts no code.
_CODE = (
    r"(?P<code>^[ \t]*(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})(?s:.*?)(?:^[ \t]*(?P=fence)|\Z)"
    r"|^[ \t]*>[ \t>]*(?P<quoted>`{3,}(?=[^`\n]*$)|~{3,})(?s:.*?)"
    r"(?:\n[ \t]*>[ \t>]*(?P=quoted)|(?=\n(?![ \t]*>)|\Z))"
    r"|(?<!`)(?<!(?<!\\)\\)(?P<tick>`+)(?!`)[^\n]*?(?<!`)(?P=tick)(?!`))"
)
# The alt text of ![alt]. It stops at the next "![", so that many links that are
# not closed cannot make the search slow.
_ALT = r"[^\]!]*(?:!(?!\[)[^\]!]*){0,200}"
# An HTML attribute. A quoted value stops at the next "<img", for the same reason. The
# "(?!...)" allow only a whole name and a whole value: "a=b/c/d" has many other readings.
_ATTR = (
    r"(?P<name>[^\s/\"'<>=]+)(?![^\s/\"'<>=])(?:\s*=\s*(?:"
    r"\"(?P<double>[^\"<]*(?:<(?!img)[^\"<]*){0,1000})\""
    r"|'(?P<single>[^'<]*(?:<(?!img)[^'<]*){0,1000})'"
    r"|(?P<plain>[^\s\"'<>`]+)(?![^\s\"'<>`])))?"
)
_ATTR_RE = re.compile(_ATTR, re.IGNORECASE)
# A whole <img ...> tag with up to 100 attributes. It may be split over lines.
_IMG_TAG = (
    r"""<img(?=[\s/])(?:(?:[\s/]+|(?<=["']))"""
    + re.sub(r"\?P<\w+>", "?:", _ATTR)
    + r"){0,100}[\s/]*>"
)
# The attributes of a picture that may stand without a value. Other words without one are
# the text after a tag whose ">" is missing.
_BARE_NAMES = frozenset(
    "alt autofocus controls crossorigin height hidden inert ismap itemscope src title width".split()
)
_NAME_RE = re.compile(r"[a-z_:@][\w:.@-]*", re.IGNORECASE | re.ASCII)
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

# Matches code, <img ...>, ![alt](path) and ![alt](<path>), the last two with an optional
# title. A bare path may hold spaces and one pair of nested parentheses. A run of spaces is taken
# whole, so that a broken link cannot make the search slow. Embedded pictures are
# not scanned: a large one would take gigabytes of memory here.
_RELATIVE_RE = re.compile(
    _CODE + rf"|(?P<img>{_IMG_TAG})" + rf"|!\[(?P<alt>{_ALT})\]\(\s*(?!<?data:)"
    r"(?:<(?P<angle>[^<>\n]*)>|(?P<bare>(?=[^\s<])"
    r"(?:[^()\s]|\([^()\n]*(?:\([^()\n]*\)[^()\n]*){0,50}\)|(?<![^\S\n])[^\S\n]+(?![^\S\n]))"
    rf"{{1,{_MAX_TARGET}}}?))(?P<title>\s+{_TITLE})?"
    r"\s*\)",
    re.MULTILINE | re.IGNORECASE,
)

# The kinds of pictures. Only linked files with these suffixes are copied, and
# only embedded pictures of these types are saved.
_PICTURE_KINDS = (
    "png apng jpg jpeg jpe jfif gif svg webp bmp tif tiff avif heic heif jp2 ico emf wmf"
)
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

    The caller of the two functions below holds the lock of PyMuPDF (library_lock.py).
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
    alt = alt.replace("\\|", "|").replace("\\", "\\\\").replace("[", "(").replace("]", ")")
    alt = alt.replace("|", "\\|")  # it would end the cell of a table
    title = title.replace("\\|", "|").replace("\\", "\\\\").replace('"', '\\"').replace("|", "\\|")
    return values.get("src", "").strip(), alt, f' "{title}"' if title else ""


def _is_whole_tag(tag: str) -> bool:
    """False if ``tag`` was not closed and runs into the text after it (#1166)."""
    if re.search(r"\n[ \t\r]*\n", tag):
        return False
    for match in _ATTR_RE.finditer(tag.rstrip("/>"), len("<img")):
        name = match["name"].lower()
        bare = match[0] == match["name"]
        if not _NAME_RE.fullmatch(name):
            return False
        if bare and name not in _BARE_NAMES and not name.startswith("data-"):
            return False
    return True


def _replace(
    pattern: re.Pattern[str],
    rewrite: Callable[[re.Match[str]], str],
    new_src: Callable[[str], str | None],
    text: str,
) -> str:
    """``pattern.sub`` with ``rewrite``, which leaves code as it is.

    A tag that may hold text after it stays. Only its ``src`` is replaced by what
    ``new_src`` gives for it, and the search goes on inside of the tag. So no text
    is lost, and the picture is not lost either when the tag was a right one.
    """
    from html import escape, unescape

    parts: list[str] = []
    done = pos = 0
    in_code = indented_code(text)
    while match := pattern.search(text, pos):
        pos = match.end()
        if match["code"] is not None or in_code(match.start()):
            if match["img"] is not None:  # it may reach beyond the code
                pos = match.start() + len("<img")
            continue
        if match["img"] is None or _is_whole_tag(match["img"]):
            parts += (text[done : match.start()], rewrite(match))
            done = pos
            continue
        pos = match.start() + len("<img")
        attributes = _ATTR_RE.finditer(text, pos, match.end())
        src = next((a for a in attributes if a["name"].lower() == "src"), None)
        if src is None:
            continue
        link = new_src(unescape(src["double"] or src["single"] or src["plain"] or "").strip())
        if link is not None:
            parts += (text[done : src.start()], f'src="{escape(link)}"')
            done = pos = src.end()
    return "".join((*parts, text[done:]))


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

    def save(mime: str, data: str, shown: str) -> str | None:
        """Save a picture and return the link to it, or ``None`` with a warning."""
        nonlocal counter
        suffix = _TYPE_SUFFIXES.get(mime.lower())
        image_bytes = None if suffix is None else _decode_picture(data)
        if image_bytes is None:
            logger.warning(
                "%s (%r, type %r); removed from the text.",
                "Unknown picture type" if suffix is None else "Failed to decode base64 image",
                shown,
                mime.lower(),
            )
            return None
        counter += 1
        filename = f"img_{counter:03d}.{suffix}"
        images_dir.mkdir(parents=True, exist_ok=True)
        (images_dir / filename).write_bytes(image_bytes)
        return f"images/{doc_name}/{filename}"

    def new_src(src: str) -> str | None:
        uri = _DATA_URI_RE.fullmatch(src)
        return None if uri is None else save(uri["type"], uri["data"], "") or ""

    def rewrite(match: re.Match[str]) -> str:
        label = match["label"]
        if match["img"] is None:
            alt, title = match["alt"], match["title"] or ""
            mime = match["type"] or match["atype"] or match["btype"]
            data = match["data"] or match["adata"] or match["bdata"] or ""
            if _BAD_WRAP_RE.search(data):
                return match[0]
        else:
            src, alt, title = _tag_link_parts(match["img"])
            uri = _DATA_URI_RE.fullmatch(src)
            if uri is None:
                return match[0]
            mime, data = uri["type"], uri["data"]
        link = save(mime, data, alt if label is None else label)
        if link is None:
            if label is not None:
                removed.add(_label_key(label))
            return ""

        if label is None:
            return f"![{alt}]({link}{title})"
        return f"{match['lead']}{link}{match['dtitle'] or ''}{match['eol']}"

    result = _replace(_BASE64_RE, rewrite, new_src, markdown)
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

    For each ``![alt](relative/path)`` match (skipping code, http/https and data URIs):
    - Resolve path relative to ``source_dir``
    - Copy to ``images_dir/{filename}``
    - Replace link with ``![alt](images/{doc_name}/{filename})``, keeping the title
    - Unusable link (missing, a folder, outside ``source_dir``): log a warning
      and leave the original text unchanged.
    - Files without a picture suffix are not copied, and their links are left.

    ``<img src="relative/path">`` becomes such a link too (#1166).
    """
    # Track the destination chosen for each already-copied source so the same
    # image referenced twice isn't duplicated, plus the set of taken names so
    # two *different* sources that share a basename (e.g. ``a/logo.png`` and
    # ``b/logo.png``) don't overwrite each other and collapse both links onto a
    # single image.
    assigned: dict[Path, str] = {}
    taken: set[str] = set()

    def copy(target: str) -> str | None:
        """Copy a picture and return the link to it, or ``None`` if the text stays."""
        if not target or target[:8].lower().startswith(("http://", "https://", "data:", "//")):
            return None
        if len(target) > _MAX_TARGET:
            logger.warning("Image path is too long: %s...; leaving original link.", target[:80])
            return None
        src = _find_linked_file(target, source_dir)
        if src is None or src.suffix.lower() not in _PICTURE_SUFFIXES:
            return None

        filename = assigned.get(src)
        if filename is None:
            # These characters would break the new link.
            name = Path(re.sub(r"[\s()<>\[\]%#?\"\\]+", "_", src.name))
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
                return None
            assigned[src] = filename
            taken.add(filename)

        return f"images/{doc_name}/{filename}"

    def rewrite(match: re.Match[str]) -> str:
        if match["img"] is None:
            alt, title = match["alt"], match["title"] or ""
            target = (match["bare"] if match["angle"] is None else match["angle"]).strip()
        else:
            target, alt, title = _tag_link_parts(match["img"])
        link = copy(target)
        return match[0] if link is None else f"![{alt}]({link}{title})"

    return _replace(_RELATIVE_RE, rewrite, copy, markdown)
