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


def _badge(version: str, source: str = "global") -> dict[str, Any]:
    base = f"https://static-cdn.jtvnw.net/badges/v1/{source}-{version}"
    return {"id": version, "image_url_1x": f"{base}/1", "image_url_2x": f"{base}/2", "image_url_4x": f"{base}/3",
            "title": f"{source} {version}", "description": "", "click_action": None, "click_url": None}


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
        # GET /chat/badges/global and /chat/badges?broadcaster_id= (Helix shape)
        self.global_badges: list[dict[str, Any]] = [
            {"set_id": "subscriber", "versions": [_badge("0"), _badge("12")]},
            {"set_id": "moderator", "versions": [_badge("1")]},
        ]
        self.channel_badges: list[dict[str, Any]] = [{"set_id": "subscriber", "versions": [_badge("12", "chan")]}]
        self.badges_fail = False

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
            if path in ("/helix/chat/badges/global", "/helix/chat/badges"):
                if self.badges_fail:
                    return httpx.Response(503, json={"message": "unavailable"})
                if path == "/helix/chat/badges":
                    if request.url.params.get("broadcaster_id") != USER_ID:
                        return httpx.Response(400, json={"message": "bad broadcaster_id"})
                    return httpx.Response(200, json={"data": self.channel_badges})
                return httpx.Response(200, json={"data": self.global_badges})
            if path == "/helix/eventsub/subscriptions" and request.method == "POST":
                body = json.loads(request.content)
                if body["type"] in self.reject_subscriptions:
                    return httpx.Response(403, json={"message": "subscription missing proper authorization"})
                self.subscriptions.append(body)
                return httpx.Response(202, json={"data": [{"id": f"sub-{len(self.subscriptions)}", **body}]})
        return httpx.Response(404, json={"message": f"fake twitch has no {request.method} {path}"})
