"""A fake Twitch (id.twitch.tv and Helix) for httpx.MockTransport."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

import httpx

from stream_hub.twitch import SCOPES

CLIENT_ID = "test-client-id"
CLIENT_SECRET = "test-client-secret"
USER_ID = "1001"
LOGIN = "streamer"


class FakeTwitch:
    def __init__(self) -> None:
        self.valid_tokens: set[str] = set()
        self.refresh_tokens: dict[str, int] = {}
        self.issued = 0
        self.scopes = list(SCOPES)
        self.revoked: list[str] = []
        self.requests: list[httpx.Request] = []
        self.live: dict[str, Any] | None = None  # GET /streams result
        self.subscriptions: list[dict[str, Any]] = []
        self.reject_subscriptions: set[str] = set()

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def issue(self) -> dict[str, Any]:
        self.issued += 1
        access, refresh = f"access-{self.issued}", f"refresh-{self.issued}"
        self.valid_tokens.add(access)
        self.refresh_tokens[refresh] = self.issued
        return {"access_token": access, "refresh_token": refresh, "scope": self.scopes, "expires_in": 14000}

    def expire_all(self) -> None:
        self.valid_tokens.clear()

    def _bearer(self, request: httpx.Request) -> str | None:
        auth = request.headers.get("authorization", "")
        return auth.split(" ", 1)[1] if " " in auth else None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.url.host == "id.twitch.tv":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if path == "/oauth2/token":
                if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
                    return httpx.Response(403, json={"message": "invalid client secret"})
                if form["grant_type"] == "authorization_code":
                    if form.get("code") != "good-code":
                        return httpx.Response(400, json={"message": "Invalid authorization code"})
                    return httpx.Response(200, json=self.issue())
                if form["grant_type"] == "refresh_token":
                    if self.refresh_tokens.pop(form.get("refresh_token", ""), None) is None:
                        return httpx.Response(400, json={"message": "Invalid refresh token"})
                    return httpx.Response(200, json=self.issue())
            if path == "/oauth2/validate":
                if self._bearer(request) not in self.valid_tokens:
                    return httpx.Response(401, json={"message": "invalid access token"})
                return httpx.Response(
                    200, json={"client_id": CLIENT_ID, "login": LOGIN, "user_id": USER_ID, "scopes": self.scopes}
                )
            if path == "/oauth2/revoke":
                self.revoked.append(form["token"])
                self.valid_tokens.discard(form["token"])
                return httpx.Response(200)
        if request.url.host == "api.twitch.tv":
            if self._bearer(request) not in self.valid_tokens or request.headers.get("client-id") != CLIENT_ID:
                return httpx.Response(401, json={"message": "Invalid OAuth token"})
            if path == "/helix/users":
                return httpx.Response(200, json={"data": [{"id": USER_ID, "login": LOGIN, "display_name": "Streamer"}]})
            if path == "/helix/streams":
                return httpx.Response(200, json={"data": [self.live] if self.live else []})
            if path == "/helix/eventsub/subscriptions" and request.method == "POST":
                body = json.loads(request.content)
                if body["type"] in self.reject_subscriptions:
                    return httpx.Response(403, json={"message": "subscription missing proper authorization"})
                self.subscriptions.append(body)
                return httpx.Response(202, json={"data": [{"id": f"sub-{len(self.subscriptions)}", **body}]})
        return httpx.Response(404, json={"message": f"fake twitch has no {request.method} {path}"})
