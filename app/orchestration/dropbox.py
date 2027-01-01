"""A Dropbox API v2 client: upload a file (one request when small, an upload session when large, the content hash checked after), make a shared link (reusing one that exists), list a folder with its
cursor and follow its changes, and receive the change webhook (the challenge GET, the signature checked over the raw bytes before anything is read).

Written from the pages saved in docs/vendor-contract/dropbox (read 2026-12-10; the sources page is docs/COMMERCE_TOOLS_SOURCES.md). What they say, and what this does about it:
  * Two hosts: RPC endpoints on `api.dropboxapi.com` take JSON in the body; content-upload endpoints on `content.dropboxapi.com` take the file in the body and their arguments as JSON in the
    `Dropbox-API-Arg` header ("Non-ASCII characters and 0x7F must use JSON \\uXXXX escape sequences"). Auth is `Authorization: Bearer <token>`.
  * `files/upload`: "Do not use this to upload a file larger than 150 MiB. Instead, create an upload session with upload_session/start." Scope `files.content.write`. The metadata answer carries `content_hash`.
  * An upload session: `upload_session/start` (`{"close": false}`, answers `session_id`), `upload_session/append_v2` (`cursor` with `session_id` and `offset`; "A single request should not upload more than
    150 MiB"), `upload_session/finish` (`cursor` and `commit` with `path`, `mode`, `autorename`). The largest file an upload session takes is 2^41 - 2^22 bytes.
  * `content_hash`: SHA-256 of each 4 MiB (4,194,304 byte) block, the digests concatenated in binary, then SHA-256 of that, in hex; "there is no block for an empty file". It is "optional" in the answer.
  * `sharing/create_shared_link_with_settings` answers a 409 when the link cannot be made; the 409 body is `error_summary` (whose "hierarchy of union tags ... can also be used for simple programmatic error
    handling via prefix matching") and `error`. `sharing/list_shared_links` takes `path` and `direct_only` and answers `links[]` with `url`, `has_more` and `cursor`.
  * `files/list_folder` takes `path`, `recursive` and `limit` ("1-2000"), answers `entries`, `cursor` and `has_more`; `list_folder/continue` takes the cursor, "to paginate through all files and retrieve updates".
  * 429: "may include a Retry-After header ... in seconds"; with none, "pause briefly before retrying, ideally using an exponential backoff". 401 asks the user to authenticate again.
  * Webhooks: the verification is a GET with a `challenge` parameter that "your app needs to respond by echoing back", with `Content-Type: text/plain` and `X-Content-Type-Options: nosniff`. A notification is
    a POST of `{"list_folder": {"accounts": [...]}, "delta": {"users": [...]}}` with `X-Dropbox-Signature`, "an HMAC-SHA256 signature of the request body, using your app secret as the signing key"; the
    payload "does not include the actual file changes", so the work is a `list_folder/continue` with the account's stored cursor. "Respond to webhooks quickly".
  * UNSTATED by the saved pages: the exact text of the `shared_link_already_exists` error and where the existing link is in it (so the existing link is looked up with list_shared_links, never read from the
    409); the `incorrect_offset` answer of an append and its `correct_offset` (the pages show the endpoint but their error unions are collapsed), so `upload` treats an append it cannot place by reading that
    field and refuses when the field is absent; get_metadata (not saved: a file is found again by listing its folder); whether a repeated notification is possible (the receiver does not depend on it).
  * The client's own choices: a file up to `single_max` goes in one request (default 32 MiB, well under the 150 MiB the page gives), a larger one in sessions of `chunk_size` (default 8 MiB).

ACCESS THAT LASTS (the OAuth guide and the `/oauth2/token` reference, read 2027-01-01 and saved in docs/vendor-contract/dropbox): access tokens "are short lived"; an app that
works when nobody is there keeps a refresh token, asked for with `token_access_type=offline`, and trades it (`grant_type=refresh_token`, form encoded, the app key and
secret as `client_id` and `client_secret`) for a new access token. A client given the refresh token asks for an access token when it first needs one, again shortly before
it runs out, and once more when a call answers 401; a client given only an access token stops when that token does.

AFTER A LOST ANSWER: a single upload, a finish and a share are settled by LOOKING (the parent folder's listing, or list_shared_links), never by resending blind; an append is resent at the same offset and a
409 that names the offset the vendor holds settles whether it landed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import httpx

from . import http
from .errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, UnreadableAnswer
from .webhook import MAX_BODY, Reply

API_URL = "https://api.dropboxapi.com/2"
CONTENT_URL = "https://content.dropboxapi.com/2"
#: where a person presses Allow and is shown a code; `token_access_type=offline` is what makes the code worth a refresh token
APPROVE_URL = "https://www.dropbox.com/oauth2/authorize?client_id={app_key}&response_type=code&token_access_type=offline"
#: an access token is renewed this many seconds before the vendor says it ends
EARLY = 300.0
BLOCK = 4 * 1024 * 1024
MIB = 1024 * 1024
#: "Do not use this to upload a file larger than 150 MiB".
UPLOAD_ENDPOINT_MAX = 150 * MIB
#: "The maximum size of a file one can upload to an upload session is 2^41 - 2^22".
SESSION_MAX = 2 ** 41 - 2 ** 22
MAX_PAGES = 1000


def token_url(api_url: str) -> str:
    """The token endpoint beside an RPC address: the same host, without the `/2`."""
    return api_url.rstrip("/").removesuffix("/2") + "/oauth2/token"


def _token(client: httpx.Client, url: str, form: Mapping[str, str], *, repeatable: bool, sleep: Callable[[float], None], max_retries: int, max_wait: float) -> dict[str, Any]:
    """One call of `/oauth2/token`. A refused code, refresh token or app secret is AuthError, like any other refused credential."""
    try:
        response = http.send(client, "POST", url, sleep=sleep, max_retries=max_retries, max_wait=max_wait, idempotent=repeatable, data=dict(form))
    except AuthError:
        raise
    except ApiError as err:
        if err.status != 400:
            raise
        try:
            body = json.loads(err.body)
        except ValueError:
            body = {}
        raise AuthError(400, [" ".join(str(body.get(k)) for k in ("error", "error_description") if body.get(k)) or "the token request was refused"]) from err
    body = DropboxClient._json(response)
    if not isinstance(body.get("access_token"), str) or not body["access_token"]:
        raise ApiError(response.status_code, ["the answer holds no access_token"])
    return body


def exchange_code(code: str, app_key: str, app_secret: str, *, api_url: str = API_URL, sleep: Callable[[float], None] = time.sleep, timeout: float = 30.0) -> tuple[str, frozenset[str]]:
    """Trade the code a person was shown for a refresh token. Returns it with the permissions Dropbox says it carries (empty when it names none). A code works once, so
    the call is never sent twice."""
    with httpx.Client(timeout=timeout) as client:
        body = _token(client, token_url(api_url), {"grant_type": "authorization_code", "code": code, "client_id": app_key, "client_secret": app_secret},
                      repeatable=False, sleep=sleep, max_retries=1, max_wait=10.0)
    if not isinstance(body.get("refresh_token"), str) or not body["refresh_token"]:
        raise ApiError(200, ["the answer holds no refresh_token"])
    return body["refresh_token"], frozenset(str(body.get("scope") or "").split())


class ContentMismatch(OrchestrationError):
    """The vendor's content_hash for the stored file is not the hash of the bytes sent: the file there is not the file given."""


class CursorReset(OrchestrationError):
    """The folder cursor is no longer valid; list the folder again from the start."""


class ConflictError(ApiError):
    """A 409 the caller can read: `.tag` is the first union tag of `error_summary`, `error` the parsed body."""

    def __init__(self, status: int, messages: list[str], tag: str, error: Mapping[str, Any]):
        super().__init__(status, messages)
        self.tag, self.error = tag, dict(error)


def content_hash(data: bytes | Iterator[bytes]) -> str:
    """The Dropbox content hash of bytes (or an iterator of byte chunks), as the content hash page describes it."""
    h = ContentHasher()
    for part in ([data] if isinstance(data, (bytes, bytearray)) else data):
        h.update(bytes(part))
    return h.hexdigest()


class ContentHasher:
    """The 4 MiB block hash, fed in chunks of any size: the block boundaries do not depend on how the bytes arrive."""

    def __init__(self) -> None:
        self._blocks = hashlib.sha256()
        self._cur = hashlib.sha256()
        self._filled = 0
        self.size = 0

    def update(self, data: bytes) -> None:
        self.size += len(data)
        view = memoryview(data)
        while len(view):
            take = min(BLOCK - self._filled, len(view))
            self._cur.update(view[:take])
            self._filled += take
            view = view[take:]
            if self._filled == BLOCK:
                self._blocks.update(self._cur.digest())
                self._cur, self._filled = hashlib.sha256(), 0

    def hexdigest(self) -> str:
        blocks = self._blocks.copy()
        if self._filled:
            blocks.update(self._cur.digest())
        return blocks.hexdigest()


def arg_header(arg: Mapping[str, Any]) -> str:
    """The Dropbox-API-Arg value: compact JSON, every non-ASCII character and 0x7F as a \\uXXXX escape so it is safe in an HTTP header."""
    return json.dumps(arg, separators=(",", ":"), ensure_ascii=True)  # ensure_ascii escapes everything outside space to ~, 0x7F included


@dataclass(frozen=True)
class UploadResult:
    path: str
    id: str
    size: int
    content_hash: str
    verified: str  #: "hash" when the vendor's content_hash was compared, "size" when it sent none
    via: str  #: "single" or "session"
    chunks: int = 1


@dataclass
class FolderListing:
    entries: list[dict[str, Any]] = field(default_factory=list)
    cursor: str = ""


class DropboxClient:
    def __init__(self, access_token: str | None = None, *, refresh_token: str | None = None, app_key: str | None = None, app_secret: str | None = None,
                 api_url: str = API_URL, content_url: str = CONTENT_URL, transport: httpx.BaseTransport | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 120.0, single_max: int = 32 * MIB, chunk_size: int = 8 * MIB):
        if refresh_token and not (app_key and app_secret):
            raise ValueError("a Dropbox refresh token needs the app key and app secret it was made with")
        if not access_token and not refresh_token:
            raise ValueError("a Dropbox access token or refresh token is required")
        if not 0 < single_max <= UPLOAD_ENDPOINT_MAX:
            raise ValueError("single_max must be above 0 and at most 150 MiB, the largest single upload the vendor documents")
        if not 0 < chunk_size <= UPLOAD_ENDPOINT_MAX:
            raise ValueError("chunk_size must be above 0 and at most 150 MiB, the largest single request the vendor documents")
        self._refresh = {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": app_key, "client_secret": app_secret} if refresh_token else None
        self._access, self._ends, self._clock = None if refresh_token else access_token, float("inf"), clock
        self._api, self._content = api_url.rstrip("/"), content_url.rstrip("/")
        self._client = httpx.Client(transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait
        self.single_max, self.chunk_size = single_max, chunk_size

    def __repr__(self) -> str:  # never shows the token
        return "DropboxClient(api=%s)" % self._api

    def close(self) -> None:
        self._client.close()

    # -- plumbing
    def _bearer(self) -> str:
        if self._refresh is not None and (self._access is None or self._clock() >= self._ends):
            body = _token(self._client, token_url(self._api), self._refresh, repeatable=True, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait)
            lasts = body.get("expires_in")
            self._access, self._ends = body["access_token"], self._clock() + float(lasts) - EARLY if isinstance(lasts, (int, float)) else float("inf")
        return self._access

    def _send(self, url: str, *, idempotent: bool, headers: dict[str, str] | None = None, renewed: bool = False, **kwargs: Any) -> httpx.Response:
        bearer = self._bearer()
        try:
            return http.send(self._client, "POST", url, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, idempotent=idempotent,
                             headers={"Authorization": "Bearer " + bearer, **(headers or {})}, **kwargs)
        except AuthError as err:
            # a refused call changed nothing, so it is safe to send again with a new access token
            if self._refresh is None or renewed or err.status != 401:
                raise
            self._access = None
            return self._send(url, idempotent=idempotent, headers=headers, renewed=True, **kwargs)
        except ApiError as err:
            if err.status == 409:
                try:
                    body = json.loads(err.body)
                except ValueError:
                    body = {}
                summary = str(body.get("error_summary") or "")
                tag = summary.split("/")[0].rstrip(".") if summary else str((body.get("error") or {}).get(".tag") or "")
                raise ConflictError(409, err.messages, tag, body) from err
            raise

    def _rpc(self, endpoint: str, arg: Mapping[str, Any] | None = None, *, idempotent: bool = False) -> dict[str, Any]:
        response = self._send("%s/%s" % (self._api, endpoint), idempotent=idempotent, headers={"Content-Type": "application/json"}, content=json.dumps(arg) if arg is not None else b"null")
        return self._json(response)

    def _content_call(self, endpoint: str, arg: Mapping[str, Any], data: bytes, *, idempotent: bool = False) -> dict[str, Any]:
        response = self._send("%s/%s" % (self._content, endpoint), idempotent=idempotent, headers={"Dropbox-API-Arg": arg_header(arg), "Content-Type": "application/octet-stream"}, content=data)
        return self._json(response)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(body, dict):
            raise UnreadableAnswer(response.status_code, ["the answer is not an object"])
        return body

    # -- folders
    def list_folder(self, path: str, *, recursive: bool = False, limit: int = 2000) -> FolderListing:
        """Every entry of a folder, following `has_more` with the cursor, and the cursor to ask for what changes next."""
        if not 1 <= limit <= 2000:
            raise ValueError("limit is 1 to 2000")
        body = self._rpc("files/list_folder", {"path": path, "recursive": recursive, "limit": limit}, idempotent=True)
        return self._drain(body)

    def list_folder_continue(self, cursor: str) -> FolderListing:
        """What changed since `cursor` (or the next page of a listing): entries, including `deleted` ones, and the new cursor. A reset cursor raises CursorReset."""
        try:
            body = self._rpc("files/list_folder/continue", {"cursor": cursor}, idempotent=True)
        except ConflictError as err:
            if err.tag == "reset":
                raise CursorReset("the folder cursor was reset") from err
            raise
        return self._drain(body)

    def _drain(self, body: dict[str, Any]) -> FolderListing:
        out = FolderListing()
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            out.entries.extend(e for e in body.get("entries") or [] if isinstance(e, dict))
            out.cursor = str(body.get("cursor") or out.cursor)
            if not body.get("has_more"):
                return out
            if not out.cursor or out.cursor in seen:
                raise ApiError(200, ["the folder cursor did not advance"])
            seen.add(out.cursor)
            body = self._rpc("files/list_folder/continue", {"cursor": out.cursor}, idempotent=True)
        raise ApiError(200, ["the folder listing never ended after %d pages" % MAX_PAGES])

    def find_file(self, path: str) -> dict[str, Any] | None:
        """The file at `path` read from its parent folder's listing (get_metadata is not among the saved pages), or None."""
        parent, _, name = path.rpartition("/")
        try:
            listing = self.list_folder(parent)
        except ConflictError as err:
            if err.tag == "path":
                return None
            raise
        for e in listing.entries:
            if e.get(".tag") == "file" and str(e.get("path_lower")) == path.lower():
                return e
        return None

    # -- download
    def download(self, path: str, *, max_bytes: int = UPLOAD_ENDPOINT_MAX) -> bytes:
        """POST files/download: the arguments in `Dropbox-API-Arg`, no body, the file's bytes as the answer (Dropbox's HTTP reference for /2/files/download)."""
        data = self._send("%s/files/download" % self._content, idempotent=True, headers={"Dropbox-API-Arg": arg_header({"path": path})}).content
        if len(data) > max_bytes:
            raise ValueError("%s is larger than %d bytes" % (path, max_bytes))
        return data

    # -- upload
    def upload(self, path: str, source: bytes | Path, *, mode: str = "add", autorename: bool = False, verify: bool = True) -> UploadResult:
        """Put a file at `path`. `source` is the bytes or a file on disk (read in chunks, never all at once). One request up to `single_max`, an upload session beyond it; the content hash is compared after."""
        if not path.startswith("/") or path.endswith("/"):
            raise ValueError("a Dropbox path starts with / and does not end with one")
        commit = {"path": path, "mode": mode, "autorename": autorename}
        if isinstance(source, (bytes, bytearray)):
            size = len(source)
        else:
            size = Path(source).stat().st_size
        if size > SESSION_MAX:
            raise ValueError("a file over 2^41 - 2^22 bytes cannot be uploaded")
        local = ContentHasher()
        for part in self._chunks(source, self.chunk_size):
            local.update(part)
        want = local.hexdigest()
        if size <= self.single_max:
            data = bytes(source) if isinstance(source, (bytearray, bytes)) else Path(source).read_bytes()
            meta, via, chunks = self._single(commit, data, want), "single", 1
        else:
            meta, chunks = self._session(commit, source, size, want), -(-size // self.chunk_size)
            via = "session"
        return self._verified(meta, want, size, via, chunks, verify)

    @staticmethod
    def _chunks(source: bytes | Path, size: int) -> Iterator[bytes]:
        if isinstance(source, (bytes, bytearray)):
            for i in range(0, len(source), size):
                yield bytes(source[i:i + size])
            return
        with Path(source).open("rb") as fh:
            while True:
                part = fh.read(size)
                if not part:
                    return
                yield part

    def _single(self, commit: dict[str, Any], data: bytes, want: str) -> dict[str, Any]:
        try:
            return self._content_call("files/upload", commit, data)
        except OutcomeUnknown:
            found = self.find_file(commit["path"])  # "add" never overwrites, so a resend could not duplicate it, but looking first shows whether it landed
            if found is not None and found.get("content_hash") == want:
                return found
            if found is not None and commit["mode"] == "add" and not commit["autorename"]:
                raise ConflictError(409, ["a different file is at %s" % commit["path"]], "conflict", {})
            return self._content_call("files/upload", commit, data)

    def _session(self, commit: dict[str, Any], source: bytes | Path, size: int, want: str) -> dict[str, Any]:
        stream = self._chunks(source, self.chunk_size)
        first = next(stream)
        start = self._content_call("files/upload_session/start", {"close": False}, first, idempotent=True)
        sid = start.get("session_id")
        if not sid:
            raise ApiError(200, ["the answer holds no session_id"])
        offset = len(first)
        pending = next(stream, None)
        while pending is not None:
            following = next(stream, None)
            if following is None:
                break  # `pending` is the last chunk and goes with the finish
            self._append(sid, offset, pending)
            offset += len(pending)
            pending = following
        last = pending if pending is not None else b""
        return self._finish(sid, offset, last, commit, want)

    def _append(self, sid: str, offset: int, chunk: bytes) -> None:
        """Append at `offset`. A lost answer is settled by sending the same chunk at the same offset again: if it had landed, the 409 names the offset the vendor holds."""
        for _ in range(3):
            try:
                self._content_call("files/upload_session/append_v2", {"cursor": {"session_id": sid, "offset": offset}, "close": False}, chunk)
                return
            except OutcomeUnknown:
                continue
            except ConflictError as err:
                held = (err.error.get("error") or {}).get("correct_offset") if isinstance(err.error.get("error"), dict) else None
                if err.tag != "incorrect_offset" or not isinstance(held, int):
                    raise
                if held == offset + len(chunk):
                    return  # it landed
                if offset < held < offset + len(chunk):
                    chunk, offset = chunk[held - offset:], held  # part of it landed
                    continue
                raise ApiError(409, ["the session holds %d bytes, this client is at %d" % (held, offset)]) from err
        raise ApiError(0, ["an append got no answer three times"], retryable=True)

    def _finish(self, sid: str, offset: int, last: bytes, commit: dict[str, Any], want: str) -> dict[str, Any]:
        arg = {"cursor": {"session_id": sid, "offset": offset}, "commit": commit}
        try:
            return self._content_call("files/upload_session/finish", arg, last)
        except OutcomeUnknown:
            found = self.find_file(commit["path"])
            if found is not None and found.get("content_hash") == want:
                return found
            return self._content_call("files/upload_session/finish", arg, last)  # not found: the session is still open, and a finish that was not applied is safe to send again

    @staticmethod
    def _verified(meta: dict[str, Any], want: str, size: int, via: str, chunks: int, verify: bool) -> UploadResult:
        got = meta.get("content_hash")
        if verify:
            if isinstance(got, str):
                if got != want:
                    raise ContentMismatch("the stored file's content_hash %s is not the hash %s of the bytes sent" % (got, want))
                verified = "hash"
            else:
                if meta.get("size") != size:
                    raise ContentMismatch("the stored file is %s bytes, %d were sent, and no content_hash came back" % (meta.get("size"), size))
                verified = "size"
        else:
            verified = "none"
        return UploadResult(path=str(meta.get("path_display") or meta.get("path_lower") or ""), id=str(meta.get("id") or ""), size=int(meta.get("size", size)), content_hash=str(got or want),
                            verified=verified, via=via, chunks=chunks)

    # -- sharing
    def create_shared_link(self, path: str) -> str:
        """A shared link for `path`: a new one, or the one already there when the vendor answers that a link exists (matched by prefix on `error_summary`, as the vendor advises)."""
        try:
            body = self._rpc("sharing/create_shared_link_with_settings", {"path": path}, idempotent=True)
        except ConflictError as err:
            if err.tag != "shared_link_already_exists":
                raise
            existing = self.list_shared_links(path)
            if not existing:
                raise ApiError(409, ["the vendor says a link exists but none is listed for %s" % path]) from err
            return existing[0]
        if not isinstance(body.get("url"), str) or not body["url"]:
            raise ApiError(200, ["the answer holds no url"])
        return body["url"]

    def list_shared_links(self, path: str) -> list[str]:
        urls: list[str] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            arg: dict[str, Any] = {"path": path, "direct_only": True}
            if cursor:
                arg["cursor"] = cursor
            body = self._rpc("sharing/list_shared_links", arg, idempotent=True)
            urls.extend(str(link["url"]) for link in body.get("links") or [] if isinstance(link, dict) and link.get("url"))
            cursor = body.get("cursor")
            if not body.get("has_more"):
                return urls
            if not cursor or cursor in seen:
                raise ApiError(200, ["the link listing did not advance"])
            seen.add(cursor)
        raise ApiError(200, ["the link listing never ended"])


# --------------------------------------------------------------------------------------------- following a folder
class FolderWatcher:
    """Folder changes without repeats: `poll` returns what changed since the last committed cursor, and the cursor moves only when the caller `commit`s, so a poll whose work failed is asked again."""

    def __init__(self, client: DropboxClient, path: str, cursor: str | None = None, *, recursive: bool = False):
        self.client, self.path, self.recursive, self.cursor = client, path, recursive, cursor

    def poll(self) -> FolderListing:
        if self.cursor is None:
            return self.client.list_folder(self.path, recursive=self.recursive)
        try:
            return self.client.list_folder_continue(self.cursor)
        except CursorReset:
            return self.client.list_folder(self.path, recursive=self.recursive)  # a reset cursor means start over: every entry is offered again

    def commit(self, listing: FolderListing) -> None:
        if listing.cursor:
            self.cursor = listing.cursor


# --------------------------------------------------------------------------------------------- the webhook receiver
def sign(app_secret: str, body: bytes) -> str:
    """The value of X-Dropbox-Signature: the hex HMAC-SHA256 of the raw body keyed by the app secret."""
    return hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


class DropboxWebhookReceiver:
    """Answers the verification GET with the challenge, and takes a change notification: the signature over the raw bytes first, then one call of `handler(account_id)` per account named."""

    def __init__(self, app_secret: str, handler: Callable[[str], None]):
        self.app_secret, self.handler = app_secret, handler
        self.refused: list[str] = []
        self.failures = 0

    def challenge(self, query: Mapping[str, str]) -> Reply:
        value = query.get("challenge")
        if value is None:
            self.refused.append("no_challenge")
            return Reply(400)
        # The two headers are the vendor's own instruction, "to avoid introducing a reflected XSS vulnerability".
        return Reply(200, {"Content-Type": "text/plain", "X-Content-Type-Options": "nosniff"}, value.encode("utf-8"))

    def handle(self, headers: Mapping[str, str], body: bytes) -> Reply:
        h = {k.lower(): v for k, v in headers.items()}
        if len(body) > MAX_BODY:
            self.refused.append("too_large")
            return Reply(413)
        given = h.get("x-dropbox-signature") or ""
        if not given or not hmac.compare_digest(sign(self.app_secret, body), given):
            self.refused.append("bad_signature")
            return Reply(403)
        try:
            payload = json.loads(body.decode("utf-8"))
            accounts = payload["list_folder"]["accounts"]
            if not isinstance(accounts, list) or not all(isinstance(a, str) for a in accounts):
                raise ValueError("accounts is not a list of ids")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            self.refused.append("malformed")
            return Reply(400)
        failed = False
        for account in dict.fromkeys(accounts):  # a repeated id in one notice is one piece of work
            try:
                self.handler(account)
            except Exception:  # noqa: BLE001 - a failed handler is reported as a failed notification, whatever went wrong
                self.failures += 1
                failed = True
        return Reply(500 if failed else 200)
