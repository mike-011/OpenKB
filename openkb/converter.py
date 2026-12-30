"""Document conversion pipeline for OpenKB."""

from __future__ import annotations

import hashlib
import itertools
import logging
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from itertools import chain, count
from pathlib import Path

import pymupdf

from openkb.config import resolve_effective_config
from openkb.excel import EXCEL_EXTENSIONS, excel_to_markdown
from openkb.images import convert_pdf_with_images, copy_relative_images, extract_base64_images
from openkb.library_lock import uses_pymupdf
from openkb.locks import atomic_write_text, kb_ingest_lock
from openkb.mutation import publish_new_file
from openkb.raw_guard import refuse_if_edited
from openkb.script_pages import is_long_script
from openkb.script_text import SCRIPT_LANGUAGES, decode_if_cyrillic, script_to_markdown
from openkb.state import HashRegistry

logger = logging.getLogger(__name__)


@dataclass
class ConvertResult:
    """Result returned by :func:`convert_document`."""

    raw_path: Path | None = None
    source_path: Path | None = None
    is_long_doc: bool = False
    skipped: bool = False
    file_hash: str | None = None  # For deferred hash registration
    doc_name: str | None = None  # Stable wiki name (collision-resistant)
    replaces_raw: bool = False  # raw_path is a new version of the document's own file
    old_raw_hashes: tuple[str, ...] = ()  # checksums that own file had when it was added


def _registry_path(path: Path, kb_dir: Path) -> str:
    """Portable path string used as the registry's identity key.

    Relative-to-KB posix when the file lives inside the KB (stable across
    machines/checkouts), absolute posix otherwise. Both paths are fully
    resolved (symlinks followed) before comparison. Only a link that lies
    inside the KB is named by its own place, not by its target (#710): the
    link belongs to the KB, the target may be any file of the user.
    """
    resolved_path = path.resolve()
    resolved_kb = kb_dir.resolve()
    if path.is_symlink() and path.parent.resolve().is_relative_to(resolved_kb):
        resolved_path = path.parent.resolve() / path.name
    if resolved_path.is_relative_to(resolved_kb):
        return resolved_path.relative_to(resolved_kb).as_posix()
    return resolved_path.as_posix()


_WORD_CHAR_RE = re.compile(r"\w")
_SUFFIX_LEN = 8
_MAX_STEM_LEN = 40
_JOINERS = "\u200c\u200d"  # zero-width non-joiner and joiner


def _hyphenate_unsafe(text: str) -> str:
    """Replace each run of characters that do not belong in a name with a hyphen.

    ``\\w`` does not match combining marks, so the vowel signs of Hindi, Tamil
    and similar scripts are kept here (#631). A mark is kept only after a kept
    letter or digit: the variation selector of an emoji goes with the emoji.

    A zero-width joiner or non-joiner never becomes a hyphen. It stays between
    two letters, where Persian and Sinhala need it (#643), and is removed
    anywhere else.
    """
    chars: list[str] = []
    in_word = False
    for index, char in enumerate(text):
        if char in _JOINERS:
            if in_word and _WORD_CHAR_RE.match(text, index + 1):
                chars.append(char)
            continue
        in_word = bool(_WORD_CHAR_RE.match(char)) or (
            in_word and unicodedata.category(char) in ("Mn", "Mc")
        )
        chars.append(char if in_word or char == "-" else " ")
    return re.sub(" +", "-", "".join(chars))


def _sanitize_stem(stem: str) -> str:
    """Sanitize and cap ``stem``, appending a hash suffix if truncated.

    ``doc_name`` (this function's return value) can appear twice in the
    per-add staging path (staging dir name + images subdir), so an
    unbounded stem risks Windows' ~260-char path limit. The suffix is a
    hash of the FULL cleaned stem (not just the truncated prefix) so two
    different overlong stems sharing the same prefix don't collide.
    """
    normalized = unicodedata.normalize("NFKC", stem)
    cleaned = _hyphenate_unsafe(normalized).strip("-") or "document"
    if len(cleaned) > _MAX_STEM_LEN:
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:_SUFFIX_LEN]
        cleaned = f"{cleaned[:_MAX_STEM_LEN].rstrip('-' + _JOINERS)}-{digest}"
    return cleaned


def _name_taken(candidate: str, registry: HashRegistry) -> bool:
    """True when ``candidate`` is claimed by another registered document.

    Case is ignored: Windows and macOS see ``Report`` and ``report`` as one
    file, so the second document would overwrite the first (#553).

    The registry is the single authority on ownership: artifacts on disk
    without a registry entry are either leftovers of a failed ingest of
    this same source (must be adoptable so a retry keeps its clean name)
    or out-of-contract manual drops — both are overwritten, matching
    pre-collision-fix behaviour for unclaimed files. Not in raw/, see below.
    """
    wanted = candidate.casefold()
    for meta in registry.all_entries().values():
        entry_name = meta.get("doc_name") or Path(meta.get("name", "")).stem
        if unicodedata.normalize("NFKC", entry_name).casefold() == wanted:
            return True
    return False


def source_key(src: Path, kb_dir: Path, registry: HashRegistry) -> str:
    """Registry path of ``src``; for a link, its target's if only that one is known.

    Older releases registered a link in raw/ under its target.
    """
    key = _registry_path(src, kb_dir)
    if src.is_symlink() and registry.get_by_path(key) is None:
        target_key = _registry_path(src.resolve(), kb_dir)
        if registry.get_by_path(target_key) is not None:
            return target_key
    return key


def _own_raw_file(
    doc_name: str, suffix: str, kb_dir: Path, registry: HashRegistry
) -> tuple[str | None, tuple[str, ...]]:
    """Name of the file in raw/ that the document has already, and the checksums it had
    when it was added. The file keeps its name. Releases up to 0.3.0 kept the old entry
    at each update, so there can be more than one."""
    raw_dir = kb_dir / "raw"
    found: dict[str, list[str]] = {}
    for file_hash, meta in registry.all_entries().items():
        if (meta.get("doc_name") or Path(meta.get("name", "")).stem) != doc_name:
            continue
        # Entries of older releases have no raw_path: the file has its own name.
        own_file = kb_dir / (meta.get("raw_path") or f"raw/{meta.get('name')}")
        if own_file.suffix == suffix and own_file.parent.resolve() == raw_dir.resolve():
            found.setdefault(own_file.name, []).append(file_hash)
    for name, hashes in found.items():
        return name, tuple(hashes)
    return None, ()


def _new_raw_name(
    doc_name: str, suffix: str, file_hash: str, path_key: str, kb_dir: Path, registry: HashRegistry
) -> str:
    """Name for a new file in raw/, never one that would destroy another file.

    It is ``{doc_name}{suffix}``, with a hash suffix when that is a link, belongs
    to another document or has other content: it may be a file the user has put
    there and not added yet (#709).
    """
    raw_dir = kb_dir / "raw"
    digest = hashlib.sha256(path_key.encode("utf-8")).hexdigest()[:_SUFFIX_LEN]
    numbered = (f"{doc_name}-{digest}-{n}" for n in count(2))
    for stem in chain([doc_name, f"{doc_name}-{digest}"], numbered):
        target = raw_dir / f"{stem}{suffix}"
        if target.is_symlink() or registry.get_by_path(_registry_path(target, kb_dir)):
            continue
        if not target.exists():
            return target.name
        if target.is_file() and HashRegistry.hash_file(target) == file_hash:
            return target.name
    raise AssertionError("unreachable: the names never end")  # pragma: no cover


def publish_raw_copy(
    staged: Path,
    file_hash: str,
    doc_name: str,
    src: Path,
    identity: str | None,
    kb_dir: Path,
) -> tuple[Path, bool]:
    """Move ``staged``, the copy of ``src``, into raw/ without replacing any file (#712).

    The name was chosen before the conversion. If a file has appeared there
    since, the copy gets the next free name; a file with the same content is
    used as the copy. Returns the file and whether it was created here. Nothing new is
    written through a raw/ that is a link to another place.
    """
    from openkb.schema import refuse_linked_raw

    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    target = kb_dir / "raw" / staged.name
    while True:
        if not os.path.lexists(target):
            refuse_linked_raw(kb_dir)  # also when the file has gone during the conversion
        try:
            publish_new_file(staged, target)
            return target, True
        except FileExistsError:
            pass
        if (
            target.is_file()
            and not target.is_symlink()
            and HashRegistry.hash_file(target) == file_hash
        ):
            staged.unlink()
            return target, False
        path_key = identity or source_key(src, kb_dir, registry)
        target = target.with_name(
            _new_raw_name(doc_name, staged.suffix, file_hash, path_key, kb_dir, registry)
        )


def resolve_doc_name(
    src: Path,
    kb_dir: Path,
    registry: HashRegistry,
    *,
    persist_legacy: bool = True,
    path_key: str | None = None,
) -> str:
    """Resolve the stable wiki name for ``src`` (Scheme A).

    Identity is keyed by path: a source we've seen before (same path, even
    with new content) keeps its name so re-ingest overwrites in place.
    Legacy registry entries (written before the path index) are matched by
    stem and backfilled with the path. A brand-new source keeps the clean
    sanitized stem unless another document already owns that name, in which
    case it gets a deterministic ``-{sha256(path)[:8]}`` suffix.
    """
    explicit_identity = path_key is not None
    if path_key is None:
        path_key = source_key(src, kb_dir, registry)
    if explicit_identity:
        # Remote objects have no filesystem path. Skip the legacy stem backfill
        # so a cloud file cannot attach itself to an unrelated local document.
        return resolve_doc_name_from_key(src.stem, path_key, registry)

    known = registry.get_by_path(path_key)
    if known is not None:
        stored = known.get("doc_name") or Path(known.get("name", "")).stem
        if stored:
            return stored

    legacy = registry.find_legacy_by_stem(src.stem)
    if legacy is not None:
        file_hash, meta = legacy
        meta = dict(meta)
        name = meta.get("doc_name") or Path(meta.get("name", "")).stem
        if persist_legacy:
            meta["doc_name"] = name
            meta["path"] = path_key
            registry.add(file_hash, meta)  # backfill + persist
        return name

    return resolve_doc_name_from_key(src.stem, path_key, registry)


def resolve_doc_name_from_key(stem: str, path_key: str, registry: HashRegistry) -> str:
    """Collision-resistant wiki name for a synthetic identity ``path_key``.

    Same rules as :func:`resolve_doc_name` minus the legacy-by-stem
    backfill (a filesystem-migration concern that must not fire for sources
    with no real path, e.g. cloud imports). A source already registered
    under ``path_key`` keeps its stored ``doc_name``; otherwise the
    sanitized ``stem`` is used, with a deterministic
    ``-{sha256(path_key)[:8]}`` suffix when another document owns it, and a
    number when that one is taken too.
    """
    known = registry.get_by_path(path_key)
    if known is not None:
        stored = known.get("doc_name") or Path(known.get("name", "")).stem
        if stored:
            return stored

    return free_doc_name(stem, path_key, registry)


def free_doc_name(stem: str, path_key: str, registry: HashRegistry) -> str:
    """The first name for the source ``path_key`` that no document has.

    Also the name with the digest can be taken: a document keeps it when the file it
    was made for has got another one (#874).
    """
    candidate = _sanitize_stem(stem)
    digest = hashlib.sha256(path_key.encode("utf-8")).hexdigest()[:_SUFFIX_LEN]
    numbered = (f"{candidate}-{digest}-{n}" for n in itertools.count(2))
    names = itertools.chain([candidate, f"{candidate}-{digest}"], numbered)
    return next(name for name in names if not _name_taken(name, registry))


class PdfPasswordError(ValueError):
    """The PDF cannot be read without its password (#553)."""


@uses_pymupdf
def get_pdf_page_count(path: Path) -> int:
    """Return the number of pages in the PDF at *path* using pymupdf.

    Raises ``PdfPasswordError`` for a PDF that needs a password to open.
    """
    with pymupdf.open(str(path)) as doc:
        if doc.needs_pass:
            raise PdfPasswordError(
                f"{path.name} is protected by a password. "
                "Remove the password, then add the file again."
            )
        return doc.page_count


# Picture links without a description: ``![](...)``, and ``![image](...)`` as
# ``convert_pdf_with_images`` writes them.
_BARE_IMAGE_LINK_RE = re.compile(r"!\[(?:image)?\]\([^)]*\)")


class NoTextError(ValueError):
    """The document has pages or pictures, but no text to compile (#554)."""


_BINARY_SUFFIXES = frozenset({".pdf", ".docx", ".pptx", ".xlsx", ".xls"})


def is_empty_file(path: Path) -> bool:
    """True for a file of zero bytes, or a text file with only white space (#680)."""
    if path.stat().st_size == 0:
        return True
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return False
    try:
        with path.open(encoding="utf-8-sig") as lines:
            return not any(line.strip() for line in lines)
    except UnicodeDecodeError:
        return False  # another encoding, so there is something in it


def _scan_error(src: Path) -> NoTextError:
    return NoTextError(
        f"{src.name} has no text. It is probably a scan: "
        "run text recognition (OCR) on it first, then add the result."
    )


@uses_pymupdf
def _pdf_to_markdown(src: Path, doc_name: str, images_dir: Path) -> str:
    return convert_pdf_with_images(src, doc_name, images_dir)


@uses_pymupdf
def _pdf_has_text(path: Path) -> bool:
    """True when a page of the PDF has a letter or a digit."""
    with pymupdf.open(str(path)) as doc:
        return any(re.search(r"\w", page.get_text()) for page in doc)


def _require_text(markdown: str, src: Path) -> None:
    """Raise ``NoTextError`` when *markdown* has no letter or digit outside picture links.

    Without text the model has nothing to summarise and makes something up (#554).
    """
    if re.search(r"\w", _BARE_IMAGE_LINK_RE.sub("", markdown)):
        return
    if src.suffix.lower() == ".pdf":
        raise _scan_error(src)
    raise NoTextError(f"{src.name} has no text, so there is nothing to add.")


def convert_document(
    src: Path,
    kb_dir: Path,
    *,
    staging_dir: Path | None = None,
    identity: str | None = None,
) -> ConvertResult:
    """Convert a document and integrate it into the knowledge base.

    Raises ``NoTextError`` when the converted document has no text (#554).

    Steps:
    1. Hash-check — skip if already known.
    2. Copy source to ``raw/``.
    3. If PDF and page count >= threshold → return :attr:`ConvertResult.is_long_doc`.
    4. If ``.md`` — read, process relative images, save to ``wiki/sources/``.
    5. If a script — decode it and wrap the code in a code block.
    6. Otherwise — run MarkItDown or ``excel.py``, extract base64 images,
       save to ``wiki/sources/``.
    7. Register hash in the registry.
    """
    from openkb.schema import refuse_linked_raw, refuse_links_outside

    with kb_ingest_lock(kb_dir / ".openkb"):
        # ------------------------------------------------------------------
        # Load config & state
        # ------------------------------------------------------------------
        openkb_dir = kb_dir / ".openkb"
        refuse_links_outside(kb_dir / "wiki")
        config = resolve_effective_config(kb_dir)[0]
        threshold: int = config.get("pageindex_threshold", 20)
        artifact_root = staging_dir if staging_dir is not None else kb_dir
        registry = HashRegistry(openkb_dir / "hashes.json")

        # ------------------------------------------------------------------
        # 1. Hash check + identity resolution
        # ------------------------------------------------------------------
        file_hash = HashRegistry.hash_file(src)
        src_key = source_key(src, kb_dir, registry)
        from openkb import doc_names

        # The content of an older version is new again under another name (#874).
        new_again = registry.is_leftover(file_hash) and not doc_names.is_settled(
            registry, file_hash, identity or src_key
        )
        if (registry.is_known(file_hash) and not new_again) or (
            identity is None and registry.is_old_original(src_key, file_hash)
        ):
            logger.info("Skipping already-known file: %s", src.name)
            stored = registry.get(file_hash) or registry.get_by_path(src_key) or {}
            return ConvertResult(
                skipped=True,
                file_hash=file_hash,
                doc_name=stored.get("doc_name") or Path(stored.get("name", src.name)).stem,
            )
        shared = doc_names.shared_name(registry, identity or src_key, local=identity is None)
        if shared is not None:
            # The other names keep the document, this one gets its own (#874).
            doc_name = free_doc_name(src.stem, identity or src_key, registry)
        else:
            doc_name = resolve_doc_name(
                src,
                kb_dir,
                registry,
                persist_legacy=staging_dir is None,
                path_key=identity,
            )

        # ------------------------------------------------------------------
        # 2. Copy to raw/
        # ------------------------------------------------------------------
        raw_dir = artifact_root / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        replaces_raw = False
        old_hashes: tuple[str, ...] = ()
        if staging_dir is None and src.resolve().is_relative_to(raw_dir.resolve()):
            # Watch mode: the file already lives in raw/ — don't copy/rename.
            raw_dest = src
        else:
            suffix = src.suffix.lower()
            if shared is not None:
                own_name, old_hashes = doc_names.own_raw_file(shared[1], shared[0], suffix, kb_dir)
            else:
                own_name, old_hashes = _own_raw_file(doc_name, suffix, kb_dir, registry)
            if own_name is not None:
                refuse_if_edited(kb_dir / "raw" / own_name, kb_dir, *old_hashes, file_hash)
                replaces_raw = os.path.lexists(kb_dir / "raw" / own_name)
            raw_dest = raw_dir / (
                own_name
                or _new_raw_name(doc_name, suffix, file_hash, identity or src_key, kb_dir, registry)
            )
            place = kb_dir / "raw" / raw_dest.name
            there = own_name is None and place.is_file() and not place.is_symlink()
            if there and HashRegistry.hash_file(place) == file_hash:
                pass  # the same file lies there already: ``publish_raw_copy`` uses it
            elif place.is_symlink() or place.resolve() != src.resolve():
                refuse_linked_raw(kb_dir)
            shutil.copy2(src, raw_dest)

        # ------------------------------------------------------------------
        # 3. PDF long-doc detection
        # ------------------------------------------------------------------
        if src.suffix.lower() == ".pdf":
            page_count = get_pdf_page_count(src)
            if page_count >= threshold:
                # PageIndex Cloud recognises the text of a scan itself.
                if not os.environ.get("PAGEINDEX_API_KEY") and not _pdf_has_text(src):
                    raise _scan_error(src)
                logger.info(
                    "Long PDF detected (%d pages >= %d threshold): %s",
                    page_count,
                    threshold,
                    src.name,
                )
                return ConvertResult(
                    raw_path=raw_dest,
                    is_long_doc=True,
                    file_hash=file_hash,
                    doc_name=doc_name,
                    replaces_raw=replaces_raw,
                    old_raw_hashes=old_hashes,
                )

        if src.suffix.lower() in SCRIPT_LANGUAGES and is_long_script(src):
            return ConvertResult(
                raw_path=raw_dest,
                is_long_doc=True,
                file_hash=file_hash,
                doc_name=doc_name,
                replaces_raw=replaces_raw,
                old_raw_hashes=old_hashes,
            )

        # ------------------------------------------------------------------
        # 4/5. Convert to Markdown
        # ------------------------------------------------------------------
        sources_dir = artifact_root / "wiki" / "sources"
        sources_dir.mkdir(parents=True, exist_ok=True)
        images_dir = artifact_root / "wiki" / "sources" / "images" / doc_name
        images_dir.mkdir(parents=True, exist_ok=True)

        if src.suffix.lower() == ".md":
            markdown = decode_if_cyrillic(src.read_bytes()) or src.read_text(encoding="utf-8")
            markdown = copy_relative_images(markdown, src.parent, doc_name, images_dir)
            markdown = extract_base64_images(markdown, doc_name, images_dir)
        elif src.suffix.lower() == ".pdf":
            # Use pymupdf dict-mode for PDFs: text + images inline at correct positions
            markdown = _pdf_to_markdown(src, doc_name, images_dir)
        elif src.suffix.lower() in SCRIPT_LANGUAGES:
            markdown = script_to_markdown(src)
        elif src.suffix.lower() == ".txt" and (text := decode_if_cyrillic(src.read_bytes())):
            markdown = text
        elif src.suffix.lower() in EXCEL_EXTENSIONS and (table := excel_to_markdown(src)):
            markdown = table
        else:
            # Non-PDF, non-MD: use markitdown (docx, pptx, html, etc.).
            # Imported lazily: markitdown pulls in magika → onnxruntime (tens
            # of MB, slow to import) that only this branch needs. Keeping it
            # out of module import makes `import openkb` cheap and lets a
            # packaged build drop those deps when Office-format ingest isn't
            # required. markitdown appends warning filters on import but leaves
            # the CLI's front "ignore" filter in place, so no re-suppress here.
            from markitdown import MarkItDown

            mid = MarkItDown()
            result = mid.convert(str(src), keep_data_uris=True)
            # These formats link to files next to the document (#556).
            if src.suffix.lower() in (".markdown", ".html", ".htm"):
                result.markdown = copy_relative_images(
                    result.markdown, src.parent, doc_name, images_dir
                )
            markdown = result.text_content
            if src.suffix.lower() == ".csv":
                # Excel writes empty rows into a CSV file as well (#588).
                markdown = re.sub(r"(?m)^\|[ |]*\|\n?", "", markdown)
            markdown = extract_base64_images(markdown, doc_name, images_dir)

        _require_text(markdown, src)
        dest_md = sources_dir / f"{doc_name}.md"
        atomic_write_text(dest_md, markdown)

        return ConvertResult(
            raw_path=raw_dest,
            source_path=dest_md,
            file_hash=file_hash,
            doc_name=doc_name,
            replaces_raw=replaces_raw,
            old_raw_hashes=old_hashes,
        )
