"""Binding records and remote object identities."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from openkb.connectors.endpoint_address import (
    is_metadata_address,
    is_public_host,
    literal_address,
)
from openkb.stored_settings import check_text


def _checked(name: str, value: str) -> str:
    """``value`` without spaces around it; refuse what no request or answer can hold (#977)."""
    try:
        return check_text(value.strip())
    except ValueError as exc:
        raise ValueError(f"{name} {exc}.") from None


_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
# What botocore takes as a host name; anything else would fail only at sync.
_HOST_LABEL = r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
_HOST_RE = re.compile(rf"{_HOST_LABEL}(?:\.{_HOST_LABEL})*\.?")


# Region used when an endpoint is given without one: Cloudflare R2 expects
# ``auto``, and MinIO and most other S3-compatible servers accept any value.
DEFAULT_ENDPOINT_REGION = "auto"


@dataclass(frozen=True)
class S3Binding:
    """One prefix of an S3 or S3-compatible bucket bound to a knowledge base.

    ``endpoint_url`` is empty for Amazon S3. Any other provider (Cloudflare R2,
    MinIO, Hetzner, ...) is reached through its own endpoint.
    """

    name: str
    region: str
    bucket: str
    prefix: str = ""
    endpoint_url: str = ""

    provider: str = "s3"

    def location(self) -> dict[str, str]:
        found = {"region": self.region, "bucket": self.bucket, "prefix": self.prefix}
        # Only when set, so a binding saved before endpoints existed keeps the
        # same location and its sync status is not reported as stale.
        if self.endpoint_url:
            found["endpoint_url"] = self.endpoint_url
        return found

    def describe(self) -> str:
        prefix = self.prefix or ""
        if self.endpoint_url:
            return f"s3://{self.bucket}/{prefix} at {self.endpoint_url}"
        return f"s3://{self.bucket}/{prefix}"

    def page_prefix(self) -> str:
        """Registry prefix for pages compiled from this binding."""
        return f"s3://{self.bucket}/{self.prefix}"


def colliding_binding(binding: object, others: Iterable[object]) -> S3Binding | None:
    """The first of ``others`` that names its pages like ``binding`` for other objects.

    A page is named after bucket and key, without the endpoint. Two buckets of
    one name at different endpoints with overlapping prefixes would replace and
    delete each other's documents.
    """
    if not isinstance(binding, S3Binding):
        return None
    mine = binding.page_prefix()
    for other in others:
        if not isinstance(other, S3Binding) or other.endpoint_url == binding.endpoint_url:
            continue
        theirs = other.page_prefix()
        if mine.startswith(theirs) or theirs.startswith(mine):
            return other
    return None


def collision_message(binding: S3Binding, other: S3Binding) -> str:
    return (
        f"Bindings `{binding.name}` ({binding.describe()}) and `{other.name}` "
        f"({other.describe()}) read buckets of the same name at different endpoints with "
        "overlapping prefixes, so their documents would replace each other."
    )


def s3_object_identity(bucket: str, key: str) -> str:
    """Registry identity for one S3 object. A rename is a different key."""
    return f"s3://{bucket}/{key}"


def validate_binding_name(name: str) -> str:
    cleaned = name.strip()
    if not _NAME_RE.fullmatch(cleaned):
        raise ValueError(
            "Binding name must be 1-64 characters of letters, digits, '_' or '-', "
            "and must start with a letter or digit."
        )
    return cleaned


def parse_s3_endpoint(endpoint_url: str) -> str:
    """Validate an S3-compatible endpoint. Returns it normalized, or ``""`` for AWS.

    Only ``scheme://host[:port]`` is accepted: the bucket is passed separately,
    and credentials never travel inside the URL.
    """
    text = endpoint_url.strip()
    if not text:
        return ""
    hint = " Expected http(s)://host[:port], for example https://<account_id>.r2.cloudflarestorage.com."
    if any(ch.isspace() for ch in text):
        raise ValueError("S3 endpoint URL must not contain spaces." + hint)
    # Credentials are refused before anything parses the URL: the text of a
    # parser error could quote part of a secret key (``https://id:a/b@host``).
    if "@" in text:
        raise ValueError(
            "S3 endpoint URL must not contain credentials. Keys go into "
            "OPENKB_S3_ACCESS_KEY_ID and OPENKB_S3_SECRET_ACCESS_KEY."
        )
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        # The parser's own message quotes the input; it is not repeated.
        raise ValueError(
            "S3 endpoint URL is malformed (check the host and the port)." + hint
        ) from None
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("S3 endpoint URL must start with http:// or https://." + hint)
    host = parts.hostname or ""
    if not host:
        raise ValueError("S3 endpoint URL has no host." + hint)
    address = literal_address(host)
    if address is not None and is_metadata_address(address):
        # 169.254.169.254 and its kind answer cloud metadata, never S3; over
        # REST such an endpoint would let a client probe the server's network.
        raise ValueError(
            "S3 endpoint URL must not be a link-local or cloud metadata address." + hint
        )
    if address is None and not _HOST_RE.fullmatch(host):
        raise ValueError(
            "S3 endpoint host is not valid: only Latin letters, digits, '-' and '.' are "
            "allowed, and a placeholder such as <ACCOUNT_ID> must be replaced." + hint
        )
    if parts.path not in {"", "/"}:
        raise ValueError(
            "S3 endpoint URL must not contain a path. Pass the bucket with --bucket." + hint
        )
    if parts.query or parts.fragment:
        raise ValueError("S3 endpoint URL must not contain a query or a fragment." + hint)
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"{scheme}://{netloc}"


def plain_http_warning(binding: object) -> str:
    """A warning when documents would travel unencrypted to a public host, else ``""``."""
    if not isinstance(binding, S3Binding):
        return ""
    parts = urlsplit(binding.endpoint_url)
    if parts.scheme != "http" or not is_public_host(parts.hostname or ""):
        return ""
    return (
        f"Warning: {binding.endpoint_url} uses plain http, so the documents are not encrypted "
        "on the way and can be read or changed. Use https if the server has it."
    )


def parse_s3_binding(
    *,
    name: str,
    region: str,
    bucket: str,
    prefix: str = "",
    endpoint_url: str = "",
) -> S3Binding:
    cleaned_name = validate_binding_name(name)
    cleaned_endpoint = parse_s3_endpoint(endpoint_url)
    cleaned_region = _checked("S3 region", region)
    cleaned_bucket = _checked("S3 bucket", bucket)
    if not cleaned_region and cleaned_endpoint:
        cleaned_region = DEFAULT_ENDPOINT_REGION
    if not cleaned_region:
        raise ValueError(
            "S3 region is required (for example us-east-1). "
            "With --endpoint-url it defaults to 'auto'."
        )
    if not cleaned_bucket or "/" in cleaned_bucket:
        raise ValueError("S3 bucket is required and cannot contain '/'.")
    cleaned_prefix = _checked("S3 prefix", prefix)
    if cleaned_prefix.startswith("/"):
        raise ValueError("S3 prefix must not start with '/'. An empty prefix is the bucket root.")
    return S3Binding(
        name=cleaned_name,
        region=cleaned_region,
        bucket=cleaned_bucket,
        prefix=cleaned_prefix,
        endpoint_url=cleaned_endpoint,
    )


_FOLDER_IN_URL = re.compile(r"(?:/folders/|[?&]id=)([A-Za-z0-9_-]+)")
_FOLDER_ID = re.compile(r"[A-Za-z0-9_-]{10,}")


@dataclass(frozen=True)
class GDriveBinding:
    """One folder in the user's own Google Drive."""

    name: str
    folder_id: str
    provider: str = "gdrive"

    def location(self) -> dict[str, str]:
        return {"folder_id": self.folder_id}

    def describe(self) -> str:
        return f"gdrive://{self.folder_id}/"

    def page_prefix(self) -> str:
        return f"gdrive://{self.folder_id}/"


def gdrive_object_identity(folder_id: str, file_id: str) -> str:
    """Registry identity for one Google Drive file.

    The provider file id, not the display name: names can repeat inside a
    folder (same-named files would overwrite each other) while ids cannot,
    and a rename keeps the same identity.
    """
    return f"gdrive://{folder_id}/{file_id}"


def parse_gdrive_folder(folder: str) -> str:
    """Accept a folder URL or a raw folder id."""
    text = folder.strip()
    found = _FOLDER_IN_URL.search(text)
    if found:
        return found.group(1)
    if _FOLDER_ID.fullmatch(text):
        return text
    raise ValueError("Drive folder must be a folder URL or a folder id.")


def parse_gdrive_binding(*, name: str, folder: str) -> GDriveBinding:
    return GDriveBinding(name=validate_binding_name(name), folder_id=parse_gdrive_folder(folder))


@dataclass(frozen=True)
class OneDriveBinding:
    """One path in the user's own OneDrive, personal or work/school."""

    name: str
    path: str
    provider: str = "onedrive"

    def location(self) -> dict[str, str]:
        return {"path": self.path}

    def describe(self) -> str:
        return f"onedrive://{self.path}/"

    def page_prefix(self) -> str:
        return f"onedrive://{self.path}/"


def parse_onedrive_path(path: str) -> str:
    """A path from the drive root, without a leading slash."""
    text = _checked("OneDrive path", path)
    if text.startswith("/") or "\\" in text or not text:
        raise ValueError(
            "OneDrive path must start at the drive root and must not begin with a slash."
        )
    parts = text.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("OneDrive path must not contain empty, '.' or '..' segments.")
    return text


def parse_onedrive_binding(*, name: str, path: str) -> OneDriveBinding:
    return OneDriveBinding(name=validate_binding_name(name), path=parse_onedrive_path(path))
