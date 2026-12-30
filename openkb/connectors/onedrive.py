"""OneDrive list and download.

The Microsoft auth library is imported only on the real refresh and download
path; tests stub it in ``sys.modules``. This module does not import the Drive
backend.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn, Protocol, cast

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
from openkb.connectors.credentials import (
    ONEDRIVE_REFRESH_TOKEN,
    onedrive_client,
)
from openkb.connectors.model import OneDriveBinding, parse_onedrive_binding
from openkb.connectors.oauth import (
    LOOPBACK_HOST,
    LOOPBACK_PORT,
    Announce,
    AuthRejected,
    RefreshFn,
    sign_in,
    token_from_sign_in,
)
from openkb.connectors.store import upsert_binding
from openkb.connectors.sync import SignInFn

ONEDRIVE_AUTHORIZE_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
ONEDRIVE_TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
ONEDRIVE_AUTHORITY = "https://login.microsoftonline.com/common"
ONEDRIVE_SCOPE = "offline_access https://graph.microsoft.com/Files.Read"
ONEDRIVE_GRAPH_SCOPE = "https://graph.microsoft.com/Files.Read"
# Microsoft's portal text box cannot add an http://127.0.0.1 reply URL, and the
# port is ignored only for localhost. The listener still binds 127.0.0.1.
ONEDRIVE_REDIRECT_URI = f"http://localhost:{LOOPBACK_PORT}/callback"
GRAPH_ROOT = "https://graph.microsoft.com/v1.0/me/drive/root:/"
_TRANSIENT_STATUS = {429, 500, 502, 503, 504}
# One streamed read is bounded by the chunk; the running total is bounded by
# the cap. A remote file larger than the cap is rejected, never buffered whole.
DOWNLOAD_CHUNK_BYTES = 64 * 1024


class DriveItemClient(Protocol):
    """The slice of Microsoft Graph this backend uses."""

    def list_children(self, folder_path: str) -> list[dict[str, object]]:
        """Return children: ``name``, ``folder``, ``version`` items."""

    def download(self, file_path: str, dest: Path) -> None:
        """Write one file to ``dest``."""


def _load_msal() -> Any:
    try:
        import msal  # type: ignore[import-not-found]
    except ImportError as exc:
        raise missing_library("OneDrive", "onedrive") from exc
    return msal


def _translate(exc: Exception) -> NoReturn:
    status = getattr(exc, "code", None)
    wait = getattr(getattr(exc, "headers", None), "get", lambda _: None)("Retry-After")
    if status == 401:
        raise AuthExpired("OneDrive access token expired (HTTP 401)") from exc
    if status in _TRANSIENT_STATUS:
        raise TransientError(f"OneDrive transient error (HTTP {status})", wait=wait) from exc
    if status == 404:
        raise ProviderError("OneDrive has no such folder or file. Check the path.") from exc
    if status == 403:
        raise ProviderError("OneDrive refused access: the account may not read this.") from exc
    name = type(exc).__name__
    if "Timeout" in name or "URLError" in name or "Connection" in name:
        raise TransientError(f"OneDrive transient error ({name})") from exc
    detail = f"HTTP {status}" if isinstance(status, int) else name
    raise ProviderError(f"OneDrive error ({detail})") from exc


# A connection that breaks while the answer is read; urllib does not put it into a URLError.
_BROKEN_OFF = (http.client.HTTPException, ConnectionError, TimeoutError)
_NOT_COMPLETE = "The connection to OneDrive broke before everything arrived"


class _StripAuthOnCrossHost(urllib.request.HTTPRedirectHandler):
    """Drop Authorization when Graph redirects to a preauthenticated download host."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        old_host = urllib.parse.urlparse(req.full_url).netloc
        new_host = urllib.parse.urlparse(newurl).netloc
        if old_host != new_host:
            redirected.remove_header("Authorization")
        return redirected


def _quote_path(path: str) -> str:
    return urllib.parse.quote(path, safe="/")


def _children_url(folder_path: str) -> str:
    return f"{GRAPH_ROOT}{_quote_path(folder_path)}:/children"


def _content_url(file_path: str) -> str:
    return f"{GRAPH_ROOT}{_quote_path(file_path)}:/content"


def _request_json(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        _translate(exc)
    except urllib.error.URLError as exc:
        raise TransientError("OneDrive could not be reached") from exc
    except _BROKEN_OFF as exc:
        raise TransientError(_NOT_COMPLETE) from exc
    except ValueError as exc:
        raise ProviderError("OneDrive returned an answer that is not JSON.") from exc
    if not isinstance(body, dict):
        raise ProviderError("OneDrive returned a response that is not an object.")
    return body


def _stream_capped(response: Any, dest: Path) -> None:
    """Stream ``response`` into ``dest`` in chunks; a body over the cap fails.

    The cap is enforced twice: an honest ``Content-Length`` is rejected before
    anything is read, and the running total is checked per chunk for bodies
    that omit or lie about their length. A rejected download leaves no file.
    A body that is shorter than declared was cut off on the way: ``read`` gives no
    error for it, and the part would stay as the complete document (#1094).
    """
    cap = MAX_DOWNLOAD_BYTES
    oversize = f"OneDrive file exceeds the {cap}-byte download cap."
    declared = response.headers.get("Content-Length")
    if isinstance(declared, str) and declared.isdigit() and int(declared) > cap:
        raise ProviderError(oversize)
    written = 0
    try:
        with dest.open("wb") as handle:
            while True:
                chunk = response.read(DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > cap:
                    raise ProviderError(oversize)
                handle.write(chunk)
        if isinstance(declared, str) and declared.isdigit() and written < int(declared):
            raise TransientError(_NOT_COMPLETE)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def download_graph_file(url: str, token: str, dest: Path) -> None:
    """Download one Graph ``/content`` URL, without sending the bearer token off Graph."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(_StripAuthOnCrossHost)
    try:
        with opener.open(request, timeout=60) as response:
            _stream_capped(response, dest)
    except urllib.error.HTTPError as exc:
        _translate(exc)
    except urllib.error.URLError as exc:
        raise TransientError("OneDrive could not be reached") from exc
    except _BROKEN_OFF as exc:
        raise TransientError(_NOT_COMPLETE) from exc


class _GraphClient:
    def __init__(self, access_token: str) -> None:
        _load_msal()
        self._token = access_token

    def list_children(self, folder_path: str) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        first = _children_url(folder_path) + "?$select=id,name,folder,file,eTag"
        host = first.split("/")[:3]
        seen = {first}
        url: str | None = first
        while url:
            payload = _request_json(url, self._token)
            # Sync removes what the listing does not show, so half an answer must fail (#1098).
            items = payload.get("value")
            if not isinstance(items, list):
                raise ProviderError(f"OneDrive {NO_LISTING}")
            for item in items:
                name = item.get("name") if isinstance(item, dict) else None
                if not isinstance(name, str) or not name:
                    raise ProviderError(f"OneDrive {NO_LISTING}")
                etag = item.get("eTag")
                found.append(
                    {
                        "name": name,
                        "folder": "folder" in item,
                        "version": etag if isinstance(etag, str) else "",
                    }
                )
            next_link = payload.get("@odata.nextLink")
            if next_link is not None:
                # The token goes with each page, so only to the host of the first one.
                if not isinstance(next_link, str) or next_link.split("/")[:3] != host:
                    raise ProviderError(f"OneDrive {NO_LISTING}")
                check_next_page("OneDrive", next_link, seen)
            url = next_link
        return found

    def download(self, file_path: str, dest: Path) -> None:
        download_graph_file(_content_url(file_path), self._token, dest)


def _walk(client: DriveItemClient, folder_path: str) -> list[RemoteObject]:
    found: list[RemoteObject] = []
    for item in client.list_children(folder_path):
        name = item.get("name")
        if not isinstance(name, str) or not name or "/" in name or name in {".", ".."}:
            continue
        full = f"{folder_path}/{name}"
        if item.get("folder") is True:
            found.extend(_walk(client, full))
            continue
        version = item.get("version")
        found.append(
            RemoteObject(
                identity=f"onedrive://{full}",
                name=name,
                locator=full,
                version=version if isinstance(version, str) else "",
            )
        )
    return found


ClientFactory = Callable[[str], "DriveItemClient"]


class OneDriveBackend:
    """List a path recursively and download one file.

    ``client`` is either one :class:`DriveItemClient` or a factory taking
    an access token (the factory form is how the client is rebuilt with a
    fresh token). ``token_fn`` returns a renewed access token; without it
    an expired token fails the object it interrupted.
    """

    def __init__(
        self,
        binding: OneDriveBinding,
        access_token: str,
        *,
        client: DriveItemClient | ClientFactory | None = None,
        token_fn: Callable[[], str] | None = None,
    ) -> None:
        self._binding = binding
        self._token_fn = token_fn
        if client is not None and callable(client):
            self._make_client: ClientFactory = cast(ClientFactory, client)
        elif client is not None:
            self._make_client = lambda _token: client
        else:
            self._make_client = lambda token: _GraphClient(token)
        self._client = self._make_client(access_token)

    def _renew_client(self) -> None:
        assert self._token_fn is not None
        self._client = self._make_client(self._token_fn())

    def list_objects(self) -> list[RemoteObject]:
        def action() -> list[RemoteObject]:
            try:
                return _walk(self._client, self._binding.path)
            except Exception as exc:
                if isinstance(exc, (ProviderError, TransientError)):
                    raise
                _translate(exc)

        renew = self._renew_client if self._token_fn is not None else None
        return call_renewing_once(action, renew)

    def download(self, obj: RemoteObject, dest: Path) -> None:
        if not obj.locator:
            raise ProviderError(f"OneDrive path is missing for {obj.identity}.")

        def action() -> None:
            try:
                self._client.download(obj.locator, dest)
            except Exception as exc:
                if isinstance(exc, (ProviderError, TransientError)):
                    raise
                _translate(exc)

        renew = self._renew_client if self._token_fn is not None else None
        call_renewing_once(action, renew)


def _missing_client_message() -> str:
    return (
        "OneDrive credentials are missing. Set OPENKB_ONEDRIVE_CLIENT_ID and "
        "OPENKB_ONEDRIVE_CLIENT_SECRET in the environment or <kb>/.env."
    )


def run_onedrive_sign_in(kb_dir: Path, *, announce: Announce | None = None) -> str:
    """Browser sign-in. Returns the refresh token and does not write it."""
    client = onedrive_client(kb_dir)
    if client is None:
        raise ProviderError(_missing_client_message())
    client_id, secret = client
    return sign_in(
        authorize_url=ONEDRIVE_AUTHORIZE_URL,
        token_url=ONEDRIVE_TOKEN_URL,
        client_id=client_id,
        client_secret=secret,
        scopes=ONEDRIVE_SCOPE,
        redirect_uri=ONEDRIVE_REDIRECT_URI,
        extra_params={"prompt": "consent"},
        announce=announce,
        host=LOOPBACK_HOST,
    )


def _default_refresh(kb_dir: Path, refresh_token: str) -> tuple[str, str | None]:
    client = onedrive_client(kb_dir)
    if client is None:
        raise ProviderError(_missing_client_message())
    client_id, secret = client
    msal = _load_msal()
    app = msal.ConfidentialClientApplication(
        client_id,
        authority=ONEDRIVE_AUTHORITY,
        client_credential=secret,
    )
    try:
        result = app.acquire_token_by_refresh_token(refresh_token, scopes=[ONEDRIVE_GRAPH_SCOPE])
    except Exception as exc:
        _translate(exc)
    if not isinstance(result, dict):
        raise ProviderError("Token endpoint returned a response that is not an object.")
    error = result.get("error")
    if error:
        code = str(error)
        if code in {"invalid_grant", "invalid_client", "interaction_required", "consent_required"}:
            raise AuthRejected(f"Sign-in was rejected ({code}).")
        raise ProviderError(f"Token endpoint returned {code}.")
    access = result.get("access_token")
    if not isinstance(access, str) or not access:
        raise ProviderError("Token endpoint did not return an access token.")
    rotated = result.get("refresh_token")
    new_refresh = rotated if isinstance(rotated, str) and rotated else None
    return access, new_refresh


def access_token_for(
    kb_dir: Path,
    *,
    non_interactive: bool,
    sign_in_hook: SignInFn | None = None,
    refresh: RefreshFn | None = None,
    announce: Announce | None = None,
) -> str:
    """Return an access token. ``--non-interactive`` never calls the sign-in hook."""
    if onedrive_client(kb_dir) is None:
        raise ProviderError(_missing_client_message())

    def browser_sign_in() -> object:
        if sign_in_hook is not None:
            return sign_in_hook()
        return run_onedrive_sign_in(kb_dir, announce=announce)

    return token_from_sign_in(
        kb_dir,
        token_key=ONEDRIVE_REFRESH_TOKEN,
        refresh=refresh or (lambda token: _default_refresh(kb_dir, token)),
        sign_in=browser_sign_in,
        non_interactive=non_interactive,
    )


def prepare_onedrive_binding(
    kb_dir: Path,
    *,
    name: str,
    path: str,
    non_interactive: bool,
    announce: Announce | None = None,
    sign_in_hook: SignInFn | None = None,
    refresh: RefreshFn | None = None,
) -> str:
    """Validate the token, then save the binding. A failure writes no binding."""
    binding = parse_onedrive_binding(name=name, path=path)
    access_token_for(
        kb_dir,
        non_interactive=non_interactive,
        sign_in_hook=sign_in_hook,
        refresh=refresh,
        announce=announce,
    )
    return upsert_binding(kb_dir, binding)
