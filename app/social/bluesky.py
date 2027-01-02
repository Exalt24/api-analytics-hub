"""Bluesky (AT Protocol): log in with an app password, refresh the short-lived token, and publish a post with links and images.

Written from docs.bsky.app ("Get started" and "Creating a post"). Tested against a stand-in only.
The access token lasts a few minutes, so a request refused for an expired token refreshes the session and is sent once more.
Link positions are counted in UTF-8 bytes. Each image is at most 1,000,000 bytes and a post carries at most four.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

from . import NEVER_SENT, PublishError

LINK = re.compile(rb"https?://[^\s]+")
MAX_GRAPHEMES = 300
MAX_IMAGE_BYTES = 1_000_000


def link_facets(text: str) -> list[dict]:
    facets = []
    for match in LINK.finditer(text.encode("utf-8")):
        url = match.group()
        # the punctuation of the sentence is not part of the address; a closing bracket is, when the address opened one
        while url[-1:] and url[-1:] in b".,;:!?)" and not (url.endswith(b")") and url.count(b"(") >= url.count(b")")):
            url = url[:-1]
        facets.append({"index": {"byteStart": match.start(), "byteEnd": match.start() + len(url)},
                       "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url.decode("utf-8")}]})
    return facets


class BlueskyClient:
    def __init__(self, handle: str, app_password: str, service: str = "https://bsky.social", http: httpx.Client | None = None):
        self._handle, self._password, self._base = handle, app_password, service + "/xrpc/"
        self._http = http or httpx.Client(timeout=20.0)
        self._session: dict | None = None

    def _post(self, method: str, token: str | None = None, **kwargs) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            return self._http.post(self._base + method, headers=headers, **kwargs)
        except httpx.HTTPError as e:
            made = method == "com.atproto.repo.createRecord" and not isinstance(e, NEVER_SENT)
            raise PublishError(f"no answer from Bluesky ({type(e).__name__})", None, made) from e

    @staticmethod
    def _check(response: httpx.Response, method: str) -> dict:
        if response.status_code >= 300:
            made = method == "com.atproto.repo.createRecord" and response.status_code >= 500
            raise PublishError(f"Bluesky answered {response.status_code} to {method}", response.status_code, made)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise PublishError(f"Bluesky answered {method} with something that could not be read", None, method == "com.atproto.repo.createRecord")
        return body

    def login(self) -> None:
        response = self._post("com.atproto.server.createSession",
                              json={"identifier": self._handle, "password": self._password})
        self._session = self._check(response, "createSession")

    def _authed(self, method: str, **kwargs) -> dict:
        if self._session is None:
            self.login()
        response = self._post(method, self._session["accessJwt"], **kwargs)
        if response.status_code in (400, 401) and "ExpiredToken" in response.text:
            refreshed = self._post("com.atproto.server.refreshSession", self._session["refreshJwt"])
            self._session = self._check(refreshed, "refreshSession")
            response = self._post(method, self._session["accessJwt"], **kwargs)
        return self._check(response, method)

    def publish(self, text: str, images: list[tuple[bytes, str, str]] = ()) -> str:
        """images are (data, mime type, alt text). Returns the at:// address of the new post."""
        if not text and not images:
            raise ValueError("nothing to post")
        # Code points are never fewer than graphemes, so this limit cannot let an over-long post through.
        if len(text) > MAX_GRAPHEMES:
            raise ValueError("a post is at most 300 characters")
        if len(images) > 4 or any(len(data) > MAX_IMAGE_BYTES for data, _, _ in images):
            raise ValueError("at most four images of 1,000,000 bytes each")
        record = {"$type": "app.bsky.feed.post", "text": text,
                  "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        if link_facets(text):
            record["facets"] = link_facets(text)
        if images:
            uploaded = [{"alt": alt, "image": self._authed("com.atproto.repo.uploadBlob", content=data,
                                                           headers={"Content-Type": mime})["blob"]}
                        for data, mime, alt in images]
            record["embed"] = {"$type": "app.bsky.embed.images", "images": uploaded}
        if self._session is None:
            self.login()
        return self._authed("com.atproto.repo.createRecord",
                            json={"repo": self._session["did"], "collection": "app.bsky.feed.post", "record": record})["uri"]
