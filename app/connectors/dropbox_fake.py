"""A stand-in for the Dropbox API v2 calls `app/orchestration/dropbox.py` makes, written from the pages saved in docs/vendor-contract/dropbox (read 2026-12-10). It is not Dropbox.

One server answers on both hosts' paths under `/2/`: `files/upload` (the file in the body, arguments in the `Dropbox-API-Arg` header as ASCII JSON), `files/upload_session/start`,
`append_v2` and `finish` (a cursor of `session_id` and `offset`), `files/download`, `files/list_folder` and `list_folder/continue` (entries with `.tag`, `path_lower`, `path_display`, `id`, `size`, `content_hash`;
`has_more`; a cursor that pages a listing and then follows changes), `sharing/create_shared_link_with_settings` and `sharing/list_shared_links`. Auth is `Authorization: Bearer`; a bad token is 401.
`throttle(n, retry_after)` answers 429 with `Retry-After` and the vendor's body; `lose_answers` applies the next n writes and drops their answer. The content hash the server stores is computed
here, separately from the client's, from the algorithm on the content hash page (SHA-256 of each 4 MiB block, concatenated, SHA-256 again).
`webhook_body` and `webhook_signature` build a notification and sign it as the webhook page says.

`POST /oauth2/token` (form encoded, on the same server) trades a code from `approve()` or a refresh token for an access token, as the OAuth guide says (read 2027-01-01):
the code exchange answers a refresh token too, and the refresh does not. `expire()` ends every access token issued so far, the one of the constructor included.

INVENTED by this stand-in, because the saved pages do not say: the text of every error summary (`path/not_found/..`, `path/conflict/file/..`, `shared_link_already_exists/..`, `reset/..`,
`incorrect_offset/..` with `correct_offset` in the error, `lookup_failed/not_found/..`, `expired_access_token/..`), the HTTP 409 for each, the token endpoint's 400 bodies and that a code works once, the URL form of a link and the id numbers, the cursor format, that `autorename` adds
` (1)` before the extension, and that a closed or unknown session answers `lookup_failed`.
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
from typing import Any
from urllib.parse import parse_qs

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "stand-in-dropbox-token"
APP_SECRET = "stand-in-dropbox-app-secret"
APP_KEY = "stand-in-dropbox-app-key"
REFRESH = "stand-in-dropbox-refresh-token"
#: what the app was given on its Permissions tab
SCOPES = "account_info.read files.metadata.read files.content.read files.content.write sharing.read sharing.write"
BLOCK = 4 * 1024 * 1024
SINGLE_LIMIT = 150 * 1024 * 1024


def server_hash(data: bytes) -> str:
    """The content hash computed the long way, straight from the page's four steps."""
    digests = b"".join(hashlib.sha256(data[i:i + BLOCK]).digest() for i in range(0, len(data), BLOCK))
    return hashlib.sha256(digests).hexdigest()


class FakeDropbox(FakeHTTP):
    def __init__(self, token: str = TOKEN):
        super().__init__()
        self.token = token
        self.files: dict[str, dict[str, Any]] = {}  #: keyed by lower case path
        self.sessions: dict[str, bytearray] = {}
        self.links: dict[str, str] = {}
        self.log: list[tuple[str, dict[str, Any]]] = []  #: (parent lower path, entry) for every change, in order
        self._ids = itertools.count(1)
        self._throttle: list[float] = []
        self.lose_answers = 0
        #: Lower case paths whose download is refused (409 restricted_content).
        self.restricted: set[str] = set()
        #: Endpoint names (a substring of the path): the next success on each is applied and then its answer is dropped.
        self.lose_on: list[str] = []
        #: When set, the next append stores only this many bytes of its body and answers nothing (a connection that broke mid body).
        self.partial_append: int | None = None
        self.snapshots: dict[str, list[dict[str, Any]]] = {}
        #: codes approved and not yet traded, and the access tokens issued and still good
        self.codes: set[str] = set()
        self.issued: set[str] = set()
        self.expired: set[str] = set()
        self.refresh_tokens: set[str] = {REFRESH}
        self.scopes = SCOPES
        #: Parts of an endpoint path that answer 500 and do nothing, until cleared.
        self.broken: set[str] = set()

    # -- oauth
    def approve(self) -> str:
        """A person pressing Allow: the code Dropbox then shows."""
        code = "stand-in-code-%d" % next(self._ids)
        self.codes.add(code)
        return code

    def generate(self) -> str:
        """The console's "Generate access token" button: an access token with no refresh token beside it."""
        access = "sl.generated-%d" % next(self._ids)
        self.issued.add(access)
        return access

    def expire(self) -> None:
        self.expired |= self.issued | {self.token}
        self.issued.clear()

    def _token_answer(self, seen: Seen) -> Answer:
        form = {k: v[0] for k, v in parse_qs(seen.body.decode("utf-8")).items()}
        if form.get("client_id") != APP_KEY or form.get("client_secret") != APP_SECRET:
            return 400, {}, {"error": "invalid_client: client_id or client_secret is wrong"}
        grant = form.get("grant_type")
        if grant == "authorization_code" and form.get("code") in self.codes:
            self.codes.discard(form["code"])
            refresh = "stand-in-refresh-%d" % next(self._ids)
            self.refresh_tokens.add(refresh)
            extra = {"refresh_token": refresh, "scope": self.scopes, "account_id": "dbid:stand-in"}
        elif grant == "refresh_token" and form.get("refresh_token") in self.refresh_tokens:
            extra = {}
        else:
            return 400, {}, {"error": "invalid_grant", "error_description": "code doesn't exist or has expired" if grant == "authorization_code" else "refresh token is invalid or revoked"}
        access = "sl.stand-in-%d" % next(self._ids)
        self.issued.add(access)
        return 200, {}, {"access_token": access, "token_type": "bearer", "expires_in": 14400, **extra}

    # -- world
    def throttle(self, times: int = 1, retry_after: float | None = 1.0) -> None:
        self._throttle.extend([retry_after if retry_after is not None else -1.0] * times)

    def put(self, path: str, data: bytes) -> dict[str, Any]:
        entry = {".tag": "file", "name": path.rsplit("/", 1)[1], "path_lower": path.lower(), "path_display": path, "id": "id:%d" % next(self._ids), "size": len(data),
                 "content_hash": server_hash(data), "rev": "%09x" % next(self._ids)}
        folder = path.lower().rsplit("/", 1)[0]
        if "/" in folder.strip("/") and not any(k.startswith(folder + "/") for k in self.files):
            # a folder that was not there before is itself a change of the folder above it, as Dropbox reports it
            shown = path.rsplit("/", 1)[0]
            self.log.append((folder.rsplit("/", 1)[0], {".tag": "folder", "name": shown.rsplit("/", 1)[1], "path_lower": folder, "path_display": shown, "id": "id:%d" % next(self._ids)}))
        self.files[path.lower()] = {**entry, "data": bytes(data)}
        self.log.append((path.lower().rsplit("/", 1)[0], dict(entry)))
        return entry

    def remove(self, path: str) -> None:
        gone = self.files.pop(path.lower())
        self.log.append((path.lower().rsplit("/", 1)[0], {".tag": "deleted", "name": gone["name"], "path_lower": gone["path_lower"], "path_display": gone["path_display"]}))

    def webhook_body(self, *accounts: str) -> bytes:
        return json.dumps({"list_folder": {"accounts": list(accounts)}, "delta": {"users": [12345678]}}, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def webhook_signature(body: bytes, secret: str = APP_SECRET) -> str:
        return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    # -- plumbing
    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        writes = "/files/upload" in seen.path or "create_shared_link" in seen.path
        if self.lose_answers and result[0] == 200 and writes:
            self.lose_answers -= 1
            return 0, {}, b"", True
        hit = next((name for name in self.lose_on if name in seen.path), None)
        if hit is not None and result[0] == 200:
            self.lose_on.remove(hit)
            return 0, {}, b"", True
        return result

    @staticmethod
    def _conflict(summary: str, error: dict[str, Any]) -> Answer:
        return 409, {}, {"error_summary": summary + "...", "error": error}

    def answer(self, seen: Seen) -> Answer:
        if any(part in seen.path for part in self.broken):
            return 500, {}, b"Internal server error"
        if seen.path == "/oauth2/token" and seen.method == "POST":
            return self._token_answer(seen)
        bearer = seen.headers.get("authorization", "").removeprefix("Bearer ")
        if bearer in self.expired:
            return 401, {}, {"error_summary": "expired_access_token/...", "error": {".tag": "expired_access_token"}}
        if bearer != self.token and bearer not in self.issued:
            return 401, {}, {"error_summary": "invalid_access_token/...", "error": {".tag": "invalid_access_token"}}
        if self._throttle:
            wait = self._throttle.pop(0)
            headers = {"Retry-After": str(int(wait))} if wait >= 0 else {}
            return 429, headers, {"error_summary": "too_many_requests/..", "error": {"reason": {".tag": "too_many_requests"}, "retry_after": int(max(wait, 0))}}
        if seen.method != "POST" or not seen.path.startswith("/2/"):
            return 404, {}, {"error_summary": "not_found"}
        endpoint = seen.path[3:]
        if endpoint.startswith("files/upload"):
            return self._upload_family(endpoint, seen)
        if endpoint == "files/download":
            path = str(json.loads(seen.headers.get("dropbox-api-arg") or "{}").get("path", "")).lower()
            if path in self.restricted:
                return self._conflict("path/restricted_content/", {".tag": "path", "path": {".tag": "restricted_content"}})
            held = self.files.get(path)
            if held is None:
                return self._conflict("path/not_found/", {".tag": "path", "path": {".tag": "not_found"}})
            return 200, {"Content-Type": "application/octet-stream"}, held["data"]
        try:
            arg = json.loads(seen.body.decode("utf-8")) if seen.body else {}
        except ValueError:
            return 400, {}, b"Error in call to API function: request body: could not decode input as JSON"
        if endpoint == "files/list_folder":
            return self._list_folder(arg)
        if endpoint == "files/list_folder/continue":
            return self._continue(arg)
        if endpoint == "sharing/create_shared_link_with_settings":
            return self._create_link(arg)
        if endpoint == "sharing/list_shared_links":
            return self._list_links(arg)
        return 404, {}, {"error_summary": "not_found"}

    # -- uploads
    def _upload_family(self, endpoint: str, seen: Seen) -> Answer:
        raw = seen.headers.get("dropbox-api-arg", "")
        try:
            raw.encode("ascii")
            arg = json.loads(raw)
        except (ValueError, UnicodeEncodeError):
            return 400, {}, b"Error in call to API function: Dropbox-API-Arg header is not ASCII JSON"
        if "\x7f" in raw:
            return 400, {}, b"Error in call to API function: 0x7F in Dropbox-API-Arg"
        body = seen.body
        if endpoint == "files/upload":
            if len(body) > SINGLE_LIMIT:
                return 400, {}, b"Error in call to API function: request body too large for files/upload"
            return self._commit(arg, body)
        if endpoint == "files/upload_session/start":
            sid = "pid_upload_session:%d" % next(self._ids)
            self.sessions[sid] = bytearray(body)
            return 200, {}, {"session_id": sid}
        cursor = arg.get("cursor") or {}
        sid, offset = cursor.get("session_id"), cursor.get("offset")
        if sid not in self.sessions:
            return self._conflict("lookup_failed/not_found/", {".tag": "lookup_failed", "lookup_failed": {".tag": "not_found"}})
        held = len(self.sessions[sid])
        if offset != held:
            return self._conflict("incorrect_offset/", {".tag": "incorrect_offset", "correct_offset": held})
        if endpoint == "files/upload_session/append_v2":
            if self.partial_append is not None:
                self.sessions[sid].extend(body[:self.partial_append])
                self.partial_append = None
                return 0, {}, b"", True  # applied in part and the connection broke: the caller gets no answer
            self.sessions[sid].extend(body)
            return 200, {}, {}
        if endpoint == "files/upload_session/finish":
            data = bytes(self.sessions[sid] + body)
            out = self._commit(arg.get("commit") or {}, data)
            if out[0] == 200:
                del self.sessions[sid]
            return out
        return 404, {}, {"error_summary": "not_found"}

    def _commit(self, commit: dict[str, Any], data: bytes) -> Answer:
        path = commit.get("path", "")
        if not path.startswith("/") or path.endswith("/"):
            return self._conflict("path/malformed_path/", {".tag": "path", "path": {".tag": "malformed_path"}})
        mode = commit.get("mode", "add")
        mode = mode if isinstance(mode, str) else mode.get(".tag")
        if path.lower() in self.files and mode == "add":
            if not commit.get("autorename"):
                return self._conflict("path/conflict/file/", {".tag": "path", "path": {"reason": {".tag": "conflict"}}})
            stem, dot, ext = path.rpartition(".") if "." in path.rsplit("/", 1)[1] else (path, "", "")
            n = 1
            while ("%s (%d)%s%s" % (stem, n, dot, ext)).lower() in self.files:
                n += 1
            path = "%s (%d)%s%s" % (stem, n, dot, ext)
        entry = self.put(path, data)
        return 200, {}, entry

    # -- folders
    def _entries(self, path: str, recursive: bool) -> list[dict[str, Any]]:
        base = path.lower().rstrip("/")
        out = []
        for key in sorted(self.files):
            parent = key.rsplit("/", 1)[0]
            if parent == base or (recursive and (parent + "/").startswith(base + "/")):
                out.append({k: v for k, v in self.files[key].items() if k != "data"})
        return out

    def _list_folder(self, arg: dict[str, Any]) -> Answer:
        path = arg.get("path", "")
        limit = arg.get("limit", 2000)
        if not isinstance(limit, int) or not 1 <= limit <= 2000:
            return 400, {}, b"Error in call to API function: limit must be 1 to 2000"
        known = {k.rsplit("/", 1)[0] for k in self.files} | {""}
        if path.lower().rstrip("/") not in known and not any(k.startswith(path.lower().rstrip("/") + "/") for k in self.files):
            return self._conflict("path/not_found/", {".tag": "path", "path": {".tag": "not_found"}})
        snapshot = self._entries(path, bool(arg.get("recursive")))
        sid = "snap%d" % next(self._ids)
        self.snapshots[sid] = snapshot
        return self._page(sid, 0, limit, (path.lower().rstrip("/"), bool(arg.get("recursive")), len(self.log)))

    def _page(self, sid: str, start: int, limit: int, mark: tuple[str, bool, int]) -> Answer:
        rows = self.snapshots[sid]
        page = rows[start:start + limit]
        end = start + len(page)
        if end < len(rows):
            return 200, {}, {"entries": page, "cursor": "pg|%s|%d|%d|%s|%d|%d" % (sid, end, limit, mark[0], int(mark[1]), mark[2]), "has_more": True}
        return 200, {}, {"entries": page, "cursor": "ch|%s|%d|%d" % (mark[0], int(mark[1]), mark[2]), "has_more": False}

    def _continue(self, arg: dict[str, Any]) -> Answer:
        parts = str(arg.get("cursor", "")).split("|")
        try:
            if parts[0] == "pg" and parts[1] in self.snapshots:
                return self._page(parts[1], int(parts[2]), int(parts[3]), (parts[4], bool(int(parts[5])), int(parts[6])))
            if parts[0] == "ch":
                base, recursive, mark = parts[1], bool(int(parts[2])), int(parts[3])
                changed = [e for parent, e in self.log[mark:] if parent == base or (recursive and (parent + "/").startswith(base + "/"))]
                return 200, {}, {"entries": changed, "cursor": "ch|%s|%d|%d" % (base, int(recursive), len(self.log)), "has_more": False}
        except (IndexError, ValueError):
            pass
        return self._conflict("reset/", {".tag": "reset"})

    # -- links
    def _create_link(self, arg: dict[str, Any]) -> Answer:
        path = str(arg.get("path", "")).lower()
        if path not in self.files:
            return self._conflict("path/not_found/", {".tag": "path", "path": {".tag": "not_found"}})
        if path in self.links:
            return self._conflict("shared_link_already_exists/", {".tag": "shared_link_already_exists"})
        entry = self.files[path]
        self.links[path] = "https://www.dropbox.com/s/%s/%s?dl=0" % (entry["id"].split(":")[1] + "zz", entry["name"])
        return 200, {}, {".tag": "file", "url": self.links[path], "name": entry["name"], "path_lower": path}

    def _list_links(self, arg: dict[str, Any]) -> Answer:
        path = str(arg.get("path", "")).lower()
        links = [{".tag": "file", "url": self.links[path], "path_lower": path}] if path in self.links else []
        return 200, {}, {"links": links, "has_more": False}
