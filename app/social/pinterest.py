"""Pinterest API v5: OAuth code exchange, token refresh and creating an image Pin.

Written from developers.pinterest.com (authorization and "Create boards and Pins"). Tested against a stand-in only.
The token endpoint takes a form body with HTTP Basic client_id:client_secret. A Pin needs the pins:write scope.
A create that times out or gets a 5xx is not repeated, because the Pin may already exist.
"""
from __future__ import annotations

import base64

import httpx

from . import NEVER_SENT, PublishError

BASE = "https://api.pinterest.com/v5"


class PinterestClient:
    def __init__(self, client_id: str, client_secret: str, http: httpx.Client | None = None):
        self._basic = "Basic " + base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._http = http or httpx.Client(timeout=20.0)
        self.base = BASE

    def _send(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = self._http.request(method, self.base + path, **kwargs)
        except httpx.HTTPError as e:
            made = path == "/pins" and not isinstance(e, NEVER_SENT)
            raise PublishError(f"no answer from Pinterest ({type(e).__name__})", None, made) from e
        if response.status_code >= 300:
            made = path == "/pins" and response.status_code >= 500
            raise PublishError(f"Pinterest answered {response.status_code} to {path}", response.status_code, made)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise PublishError(f"Pinterest answered {path} with something that could not be read", None, path == "/pins")
        return body

    def _token(self, form: dict) -> dict:
        return self._send("POST", "/oauth/token", headers={"Authorization": self._basic}, data=form)

    def exchange_code(self, code: str, redirect_uri: str) -> dict:
        return self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    def refresh(self, refresh_token: str) -> dict:
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def create_pin(self, access_token: str, board_id: str, image_url: str, title: str = "", description: str = "",
                   link: str = "") -> str:
        if not board_id or not image_url.startswith("https://"):
            raise ValueError("a Pin needs a board and an https image address")
        body = {"board_id": board_id, "media_source": {"source_type": "image_url", "url": image_url}}
        body.update({k: v for k, v in (("title", title), ("description", description), ("link", link)) if v})
        return self._send("POST", "/pins", headers={"Authorization": "Bearer " + access_token}, json=body)["id"]
