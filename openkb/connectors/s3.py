"""S3 and S3-compatible list and download. boto3 is imported only when a client is built."""

from __future__ import annotations

import re
import socket
from contextlib import closing
from pathlib import Path

from openkb.connectors.backend import (
    MAX_DOWNLOAD_BYTES,
    ProviderError,
    RemoteObject,
    TransientError,
    check_next_page,
    missing_library,
)
from openkb.connectors.endpoint_address import connect_to_checked_addresses
from openkb.connectors.model import S3Binding, s3_object_identity
from openkb.error_logins import shown_error

_TRANSIENT_STATUS = {429, 500, 502, 503, 504}
_TRANSIENT_CODES = {"SlowDown", "RequestTimeout", "Throttling", "RequestTimeoutException"}
# The server chooses the code, so only a plain word of it is shown.
_CODE_RE = re.compile(r"[A-Za-z0-9]{1,64}")
# The connection broke in the middle of a file.
_BROKEN_BODY = {"IncompleteReadError", "ResponseStreamingError"}
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
# botocore waits 60 seconds five times by default, and sync tries three times:
# 15 minutes for a server that does not answer.
_NETWORK_LIMITS: dict[str, object] = {
    "connect_timeout": 10,
    "read_timeout": 30,
    "retries": {"total_max_attempts": 3},
}


def _load_boto3():
    try:
        import boto3  # type: ignore[import-not-found]
    except ImportError as exc:
        raise missing_library("S3", "s3") from exc
    return boto3


def client_kwargs(binding: S3Binding) -> dict[str, object]:
    """Keyword arguments for ``boto3.client("s3", ...)`` apart from the keys.

    Amazon S3 (no endpoint) keeps the botocore defaults, except that botocore
    must not take an endpoint from ``AWS_ENDPOINT_URL``, ``AWS_ENDPOINT_URL_S3``
    or the AWS config file: an empty bucket of the same name on another server
    would remove every document of the binding (#743). A custom endpoint
    (Cloudflare R2, MinIO, Hetzner, ...) gets a config the S3-compatible
    providers share: SigV4, path-style addressing (``https://host/bucket/key``
    needs no per-bucket DNS name, which a local or self-hosted server lacks),
    and checksums only where the operation requires them, since not every
    provider implements the newer flexible checksums.
    """
    kwargs: dict[str, object] = {"region_name": binding.region}
    try:
        from botocore.config import Config  # type: ignore[import-not-found]
    except ImportError as exc:
        raise missing_library("S3", "s3") from exc

    if not binding.endpoint_url:
        kwargs["config"] = Config(ignore_configured_endpoint_urls=True, **_NETWORK_LIMITS)
        return kwargs
    kwargs["endpoint_url"] = binding.endpoint_url
    kwargs["config"] = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
        **_NETWORK_LIMITS,
    )
    return kwargs


def _raise_translated(exc: Exception) -> None:
    try:
        from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-not-found]
    except ImportError:
        raise ProviderError(shown_error(exc)) from exc
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
        meta = exc.response.get("ResponseMetadata", {}) if isinstance(exc.response, dict) else {}
        status = meta.get("HTTPStatusCode")
        code = str(error.get("Code", ""))
        if not _CODE_RE.fullmatch(code):
            code = ""
        if status in _TRANSIENT_STATUS or code in _TRANSIENT_CODES:
            headers = meta.get("HTTPHeaders") or {}
            raise TransientError(
                f"S3 transient error ({code or status})", wait=headers.get("retry-after")
            ) from exc
        raise ProviderError(f"S3 error ({code or status})") from exc
    if isinstance(exc, BotoCoreError):
        # botocore wraps an error of our own connection class.
        inner = getattr(exc, "kwargs", {}).get("error")
        if isinstance(inner, ProviderError):
            raise inner from exc
        if type(exc).__name__ == "EndpointConnectionError":
            unknown = isinstance(getattr(inner, "__cause__", None), socket.gaierror)
            raise TransientError(
                "S3 endpoint host name could not be resolved. Check the name and the DNS."
                if unknown
                else "S3 endpoint refused or cannot be reached. Check the host and the port."
            ) from exc
        name = type(exc).__name__
        if "Timeout" in name or "Connection" in name or name in _BROKEN_BODY:
            raise TransientError(f"S3 transient error ({name})") from exc
        raise ProviderError(f"S3 error ({name})") from exc
    raise exc


def _refuse_redirect(response_dict: dict, **_: object) -> None:
    """Stop at a redirect of a custom endpoint.

    botocore takes it for an Amazon bucket in another region and asks again
    until Python's recursion limit.
    """
    status = response_dict.get("status_code")
    if isinstance(status, int) and 300 <= status < 400:
        raise ProviderError(
            f"The S3 endpoint answered with a redirect (HTTP {status}), which is not followed. "
            "Check the endpoint URL, for example http instead of https."
        )


def _check_listing_page(page: object) -> None:
    """Refuse a listing page that is not a complete ListObjectsV2 answer.

    Sync deletes every synced document that the listing does not show, so an
    answer that only looks like an empty or short listing must fail instead:
    a body that is no listing at all (an HTML maintenance page, an empty body)
    has no ``IsTruncated``, and a server without ListObjectsV2 can say
    ``IsTruncated=true`` without the token for the next page. A page that
    contradicts itself fails too: botocore reads any ``IsTruncated`` but
    ``true`` as the end, also ``True`` and ``1``.
    """
    if not isinstance(page, dict) or "IsTruncated" not in page:
        raise ProviderError(
            "S3 listing failed: the endpoint did not return an S3 object listing. "
            "Nothing was removed."
        )
    if page.get("IsTruncated") and not page.get("NextContinuationToken"):
        raise ProviderError(
            "S3 listing failed: the endpoint returned a partial listing without a "
            "continuation token (ListObjectsV2 is not supported). Nothing was removed."
        )
    count = page.get("KeyCount")
    if (page.get("NextContinuationToken") and not page.get("IsTruncated")) or (
        count is not None and count != len(page.get("Contents") or [])
    ):
        raise ProviderError(
            "S3 listing failed: the endpoint returned a listing that contradicts itself. "
            "Nothing was removed."
        )


class S3Backend:
    """List and download one bucket prefix with caller-supplied keys."""

    def __init__(
        self,
        binding: S3Binding,
        access_key: str,
        secret_key: str,
        *,
        client=None,
    ) -> None:
        self._binding = binding
        self._access_key = access_key
        self._secret_key = secret_key
        self._client = client

    def _s3(self):
        if self._client is not None:
            return self._client
        boto3 = _load_boto3()
        try:
            client = boto3.client(
                "s3",
                aws_access_key_id=self._access_key,
                aws_secret_access_key=self._secret_key,
                **client_kwargs(self._binding),
            )
        except ValueError as exc:
            raise ProviderError(
                "S3 client could not be set up: check the endpoint host and the region of the "
                "binding."
            ) from exc
        if self._binding.endpoint_url:
            connect_to_checked_addresses(client)
            client.meta.events.register("before-parse.s3", _refuse_redirect)
        return client

    def list_objects(self) -> list[RemoteObject]:
        client = self._s3()
        kwargs: dict[str, str] = {"Bucket": self._binding.bucket}
        if self._binding.prefix:
            kwargs["Prefix"] = self._binding.prefix
        found: list[RemoteObject] = []
        seen: set[str] = set()
        try:
            paginator = client.get_paginator("list_objects_v2")
            for page in paginator.paginate(**kwargs):
                _check_listing_page(page)
                if token := page.get("NextContinuationToken"):
                    check_next_page("S3", token, seen)
                for item in page.get("Contents") or []:
                    key = item.get("Key")
                    if not isinstance(key, str) or not key or key.endswith("/"):
                        continue
                    name = key.rsplit("/", 1)[-1]
                    etag = item.get("ETag")
                    found.append(
                        RemoteObject(
                            identity=s3_object_identity(self._binding.bucket, key),
                            name=name,
                            version=etag.strip('"') if isinstance(etag, str) else "",
                        )
                    )
        except Exception as exc:
            if isinstance(exc, (ProviderError, TransientError)):
                raise
            _raise_translated(exc)
        return found

    def download(self, obj: RemoteObject, dest: Path) -> None:
        prefix = f"s3://{self._binding.bucket}/"
        if not obj.identity.startswith(prefix):
            raise ProviderError(f"Object {obj.identity} is outside bucket {self._binding.bucket}.")
        key = obj.identity[len(prefix) :]
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._stream(self._s3().get_object(Bucket=self._binding.bucket, Key=key), dest)
        except Exception as exc:
            if isinstance(exc, (ProviderError, TransientError)):
                raise
            _raise_translated(exc)

    @staticmethod
    def _stream(response: dict, dest: Path) -> None:
        """Write the body to ``dest``, at most ``MAX_DOWNLOAD_BYTES`` of it.

        boto3's own ``download_file`` has no size limit and adds a suffix to the
        file name, which makes a long Cyrillic name too long for the file system.
        """
        oversize = f"S3 object exceeds the {MAX_DOWNLOAD_BYTES}-byte download cap."
        with closing(response["Body"]) as body:
            if (response.get("ContentLength") or 0) > MAX_DOWNLOAD_BYTES:
                raise ProviderError(oversize)
            written = 0
            with dest.open("wb") as handle:
                for chunk in body.iter_chunks(_DOWNLOAD_CHUNK_BYTES):
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise ProviderError(oversize)
                    handle.write(chunk)
