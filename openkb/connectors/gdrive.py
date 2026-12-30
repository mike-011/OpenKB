"""Google Drive list and download.

The API client is imported only when a real backend is built. Tests build
the real client against a stub SDK installed in ``sys.modules``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, NoReturn, Protocol, cast

from openkb.connectors.backend import (
    MAX_DOWNLOAD_BYTES,
    NO_LISTING,
    AuthExpired,
    ProviderError,
    RemoteObject,
    TransientError,
    call_renewing_once,
    check_next_page,
    missing_library,
)
from openkb.connectors.credentials import GDRIVE_REFRESH_TOKEN, gdrive_client
from openkb.connectors.model import GDriveBinding, gdrive_object_identity, parse_gdrive_binding
from openkb.connectors.oauth import (
    GDRIVE_REDIRECT_URI,
    Announce,
    RefreshFn,
    refresh_access_token,
    sign_in,
    token_from_sign_in,
)
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import SignInFn

GDRIVE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GDRIVE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GDRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
_LIST_KIND = "drive#fileList"
_GOOGLE_MIME = "application/vnd.google-apps."  # Docs, Sheets, Forms: made in the browser
_FOLDER_MIME = f"{_GOOGLE_MIME}folder"
_TRANSIENT_STATUS = {429, 500, 502, 503, 504}


class DriveClient(Protocol):
    """The slice of the Drive API this backend uses."""

    def list_folder(self, folder_id: str) -> list[dict[str, object]]:
        """Return children: ``id``, ``name``, ``folder``, ``version`` items."""

    def download(self, file_id: str, dest: Path) -> None:
        """Write one file to ``dest``."""


def _load_google():
    try:
        from google.oauth2.credentials import Credentials  # type: ignore[import-not-found]
        from googleapiclient.discovery import build  # type: ignore[import-not-found]
        from googleapiclient.http import MediaIoBaseDownload  # type: ignore[import-not-found]
    except ImportError as exc:
        raise missing_library("Google Drive", "gdrive") from exc
    return Credentials, build, MediaIoBaseDownload


def _translate(exc: Exception) -> NoReturn:
    answer = getattr(exc, "resp", None)
    status = getattr(answer, "status", None)
    # Google answers 403 also when there were too many requests.
    if status in _TRANSIENT_STATUS or (status == 403 and "ateLimitExceeded" in _reasons(exc)):
        wait = answer.get("retry-after") if isinstance(answer, dict) else None
        raise TransientError(f"Drive transient error (HTTP {status})", wait=wait) from exc
    if status == 401:
        raise AuthExpired("Drive access token expired (HTTP 401)") from exc
    if status == 404:
        raise ProviderError(
            "Drive has no such folder or file, or the account may not see it. Check the folder id."
        ) from exc
    if status == 403 and "accessNotConfigured" in _reasons(exc):
        raise ProviderError(
            "Drive refused access: the Google Drive API is not switched on in the Google Cloud "
            "project of the client id."
        ) from exc
    if status == 403 and "LimitExceeded" in _reasons(exc):
        raise ProviderError("Drive refused access: a limit of Google is used up.") from exc
    if status == 403:
        raise ProviderError("Drive refused access: the account may not read this.") from exc
    name = type(exc).__name__
    if "Timeout" in name or "Connection" in name or name == "IncompleteRead":
        raise TransientError(f"Drive transient error ({name})") from exc
    detail = f"HTTP {status}" if isinstance(status, int) else name
    raise ProviderError(f"Drive error ({detail})") from exc


def _reasons(exc: Exception) -> str:
    """The body of an error answer; the reason stands in its JSON."""
    content = getattr(exc, "content", b"")
    return content.decode("utf-8", "replace") if isinstance(content, bytes) else ""


class _CappedWriter:
    """File handle for the media downloader that refuses to pass the size cap."""

    def __init__(self, handle: BinaryIO) -> None:
        self._handle = handle
        self._written = 0

    def write(self, chunk: bytes) -> int:
        self._written += len(chunk)
        if self._written > MAX_DOWNLOAD_BYTES:
            raise ProviderError(
                f"Google Drive file exceeds the {MAX_DOWNLOAD_BYTES}-byte download cap."
            )
        return self._handle.write(chunk)


class _GoogleClient:
    def __init__(self, access_token: str) -> None:
        credentials_cls, build, self._download_cls = _load_google()
        credentials = credentials_cls(token=access_token)
        self._service = build("drive", "v3", credentials=credentials, cache_discovery=False)

    def list_folder(self, folder_id: str) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        page_token: str | None = None
        seen: set[str] = set()
        while True:
            try:
                response = (
                    self._service.files()
                    .list(
                        q=f"'{folder_id}' in parents and trashed = false",
                        fields="kind, nextPageToken, files(id, name, mimeType, modifiedTime)",
                        pageSize=1000,
                        pageToken=page_token,
                        supportsAllDrives=False,
                    )
                    .execute()
                )
            except Exception as exc:
                if isinstance(exc, (ProviderError, TransientError)):
                    raise
                _translate(exc)
            # Sync removes what the listing does not show, so half an answer must fail (#1098).
            items = response.get("files") if isinstance(response, dict) else None
            if items is None and isinstance(response, dict) and response.get("kind") == _LIST_KIND:
                items = []
            if not isinstance(items, list):
                raise ProviderError(f"Drive {NO_LISTING}")
            for item in items:
                name = item.get("name") if isinstance(item, dict) else None
                file_id = item.get("id") if isinstance(item, dict) else None
                if not (isinstance(name, str) and isinstance(file_id, str) and name and file_id):
                    entry = file_id or name or "without an id"
                    raise ProviderError(f"Drive {NO_LISTING} The entry: {entry}")
                modified = item.get("modifiedTime")
                mime = str(item.get("mimeType"))
                found.append(
                    {
                        "id": file_id,
                        "name": name,
                        "folder": mime == _FOLDER_MIME,
                        **({"online_only": True} if mime.startswith(_GOOGLE_MIME) else {}),
                        "version": modified if isinstance(modified, str) else "",
                    }
                )
            page_token = response.get("nextPageToken")
            if not page_token:
                return found
            check_next_page("Drive", page_token, seen)

    def download(self, file_id: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        request = self._service.files().get_media(fileId=file_id)
        try:
            with dest.open("wb") as handle:
                downloader = self._download_cls(_CappedWriter(handle), request)
                done = False
                while not done:
                    try:
                        _status, done = downloader.next_chunk()
                    except Exception as exc:
                        if isinstance(exc, (ProviderError, TransientError)):
                            raise
                        _translate(exc)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise


def _walk(client: DriveClient, root_id: str, folder_id: str) -> list[RemoteObject]:
    found: list[RemoteObject] = []
    for item in client.list_folder(folder_id):
        name = item.get("name")
        file_id = item.get("id")
        if not isinstance(name, str) or not name or not isinstance(file_id, str):
            continue
        if item.get("folder") is True:
            found.extend(_walk(client, root_id, file_id))
            continue
        version = item.get("version")
        found.append(
            RemoteObject(
                identity=gdrive_object_identity(root_id, file_id),
                name=name,
                locator=file_id,
                version=version if isinstance(version, str) else "",
                online_only=item.get("online_only") is True,
            )
        )
    return found


ClientFactory = Callable[[str], "DriveClient"]


class GDriveBackend:
    """List a folder recursively and download one file.

    ``client`` is either one :class:`DriveClient` or a factory taking an
    access token (the factory form is how the client is rebuilt with a
    fresh token). ``token_fn`` returns a renewed access token; without it
    an expired token fails the object it interrupted.
    """

    def __init__(
        self,
        binding: GDriveBinding,
        access_token: str,
        *,
        client: DriveClient | ClientFactory | None = None,
        token_fn: Callable[[], str] | None = None,
    ):
        self._binding = binding
        self._token_fn = token_fn
        if client is not None and callable(client):
            self._make_client: ClientFactory = cast(ClientFactory, client)
        elif client is not None:
            self._make_client = lambda _token: client
        else:
            self._make_client = lambda token: _GoogleClient(token)
        self._client = self._make_client(access_token)

    def _renew_client(self) -> None:
        assert self._token_fn is not None
        self._client = self._make_client(self._token_fn())

    def list_objects(self) -> list[RemoteObject]:
        def action() -> list[RemoteObject]:
            try:
                return _walk(self._client, self._binding.folder_id, self._binding.folder_id)
            except Exception as exc:
                if isinstance(exc, (ProviderError, TransientError)):
                    raise
                _translate(exc)

        renew = self._renew_client if self._token_fn is not None else None
        return call_renewing_once(action, renew)

    def download(self, obj: RemoteObject, dest: Path) -> None:
        if not obj.locator:
            raise ProviderError(f"Drive file id is missing for {obj.identity}.")

        def action() -> None:
            try:
                self._client.download(obj.locator, dest)
            except Exception as exc:
                if isinstance(exc, (ProviderError, TransientError)):
                    raise
                _translate(exc)

        renew = self._renew_client if self._token_fn is not None else None
        call_renewing_once(action, renew)


def run_gdrive_sign_in(kb_dir: Path, *, announce: Announce | None = None) -> str:
    """Browser sign-in. Returns the refresh token and does not write it."""
    client = gdrive_client(kb_dir)
    if client is None:
        raise ProviderError(_missing_client_message())
    client_id, secret = client
    return sign_in(
        authorize_url=GDRIVE_AUTHORIZE_URL,
        token_url=GDRIVE_TOKEN_URL,
        client_id=client_id,
        client_secret=secret,
        scopes=GDRIVE_SCOPE,
        redirect_uri=GDRIVE_REDIRECT_URI,
        extra_params={"access_type": "offline", "prompt": "consent"},
        announce=announce,
    )


def _missing_client_message() -> str:
    return (
        "Google Drive credentials are missing. Set OPENKB_GDRIVE_CLIENT_ID and "
        "OPENKB_GDRIVE_CLIENT_SECRET in the environment or <kb>/.env."
    )


def _default_refresh(kb_dir: Path, refresh_token: str) -> tuple[str, str | None]:
    client = gdrive_client(kb_dir)
    if client is None:
        raise ProviderError(_missing_client_message())
    client_id, secret = client
    return refresh_access_token(
        token_url=GDRIVE_TOKEN_URL,
        client_id=client_id,
        client_secret=secret,
        refresh_token=refresh_token,
        scopes=GDRIVE_SCOPE,
    )


def access_token_for(
    kb_dir: Path,
    *,
    non_interactive: bool,
    sign_in_hook: SignInFn | None = None,
    refresh: RefreshFn | None = None,
    announce: Announce | None = None,
) -> str:
    """Return an access token, signing in when the refresh token is missing or rejected.

    ``--non-interactive`` never calls the sign-in hook.
    """
    if gdrive_client(kb_dir) is None:
        raise ProviderError(_missing_client_message())

    def browser_sign_in() -> object:
        if sign_in_hook is not None:
            return sign_in_hook()
        return run_gdrive_sign_in(kb_dir, announce=announce)

    return token_from_sign_in(
        kb_dir,
        token_key=GDRIVE_REFRESH_TOKEN,
        refresh=refresh or (lambda token: _default_refresh(kb_dir, token)),
        sign_in=browser_sign_in,
        non_interactive=non_interactive,
    )


def prepare_gdrive_binding(
    kb_dir: Path,
    *,
    name: str,
    folder: str,
    non_interactive: bool,
    announce: Announce | None = None,
    sign_in_hook: SignInFn | None = None,
    refresh: RefreshFn | None = None,
) -> str:
    """Validate the token, then save the binding. A failure writes no binding."""
    binding = parse_gdrive_binding(name=name, folder=folder)
    access_token_for(
        kb_dir,
        non_interactive=non_interactive,
        sign_in_hook=sign_in_hook,
        refresh=refresh,
        announce=announce,
    )
    return upsert_binding(kb_dir, binding)
