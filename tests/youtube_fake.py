"""A fake Google OAuth and YouTube Data API for httpx.MockTransport."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from stream_hub.youtube.auth import SCOPE

CLIENT_ID = "test-client.apps.googleusercontent.com"
CLIENT_SECRET = "test-google-secret"
CHANNEL_ID = "UC-streamer"


def use_google_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the hub at Google's real hostnames, which the MockTransport answers."""
    monkeypatch.setenv("STREAM_HUB_GOOGLE_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth")
    monkeypatch.setenv("STREAM_HUB_GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com")
    monkeypatch.setenv("STREAM_HUB_YOUTUBE_API_URL", "https://www.googleapis.com/youtube/v3")


def broadcast(id_: str, title: str = "My stream", chat: str | None = None, stream: str | None = None,
              started: str = "2026-12-06T18:00:00Z") -> dict[str, Any]:
    return {
        "id": id_,
        "snippet": {"title": title, "liveChatId": chat if chat is not None else f"chat-{id_}",
                    "actualStartTime": started},
        "contentDetails": {"boundStreamId": stream or f"stream-{id_}"},
        "status": {"lifeCycleStatus": "live"},
    }


def google_error(status: int, reason: str, message: str = "error") -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "message": message,
                                                  "errors": [{"reason": reason, "message": message}]}})


class FakeGoogle:
    def __init__(self) -> None:
        self.valid_tokens: set[str] = set()
        self.refresh_tokens: set[str] = set()
        self.issued = 0
        self.scope = SCOPE
        self.give_refresh_token = True
        self.revoked: list[str] = []
        self.requests: list[httpx.Request] = []
        self.channels: list[dict[str, Any]] = [{"id": CHANNEL_ID, "snippet": {"title": "Streamer"}}]
        self.subscribers = 1000
        self.broadcasts: list[dict[str, Any]] = []
        self.stream_names: dict[str, str] = {}
        # liveChatId -> list of pages to return in order; then empty pages.
        self.chat_pages: dict[str, list[dict[str, Any]]] = {}
        self.chat_errors: dict[str, httpx.Response] = {}
        self.polling_ms = 1
        self.quota_exceeded = False
        self.last_code_verifier: str | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def issue(self) -> dict[str, Any]:
        self.issued += 1
        access, refresh = f"ya29.access-{self.issued}", f"1//refresh-{self.issued}"
        self.valid_tokens.add(access)
        self.refresh_tokens.add(refresh)
        body: dict[str, Any] = {"access_token": access, "expires_in": 3599, "scope": self.scope, "token_type": "Bearer"}
        if self.give_refresh_token:
            body["refresh_token"] = refresh
        return body

    def expire_all(self) -> None:
        self.valid_tokens.clear()

    def calls(self, path_end: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith(path_end)]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, host = request.url.path, request.url.host
        if host == "oauth2.googleapis.com":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if path == "/token":
                if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
                    return httpx.Response(401, json={"error": "invalid_client", "error_description": "Unauthorized"})
                if form["grant_type"] == "authorization_code":
                    if form.get("code") != "good-code":
                        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Bad Request"})
                    self.last_code_verifier = form.get("code_verifier")
                    return httpx.Response(200, json=self.issue())
                if form["grant_type"] == "refresh_token":
                    if form.get("refresh_token") not in self.refresh_tokens:
                        return httpx.Response(
                            400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
                        )
                    body = self.issue()
                    body.pop("refresh_token", None)  # Google keeps the same refresh token
                    self.refresh_tokens.add(form["refresh_token"])
                    return httpx.Response(200, json=body)
            if path == "/revoke":
                self.revoked.append(form["token"])
                self.refresh_tokens.discard(form["token"])
                return httpx.Response(200)
        if host == "www.googleapis.com" and path.startswith("/youtube/v3/"):
            auth = request.headers.get("authorization", "")
            if auth.removeprefix("Bearer ") not in self.valid_tokens:
                return google_error(401, "authError", "Invalid Credentials")
            if self.quota_exceeded:
                return google_error(403, "quotaExceeded", "The request cannot be completed because you have exceeded your quota.")
            q = request.url.params
            name = path.removeprefix("/youtube/v3/")
            if name == "channels":
                if q.get("part") == "statistics":
                    return httpx.Response(200, json={"items": [
                        {"id": CHANNEL_ID, "statistics": {"subscriberCount": str(self.subscribers),
                                                          "hiddenSubscriberCount": False}}]})
                return httpx.Response(200, json={"items": self.channels})
            if name == "liveBroadcasts":
                assert q.get("broadcastStatus") == "active" and q.get("mine") == "true"
                return httpx.Response(200, json={"items": self.broadcasts})
            if name == "liveStreams":
                sid = q.get("id") or ""
                return httpx.Response(200, json={"items": [{"id": sid, "snippet": {"title": self.stream_names.get(sid, "Default stream key")}}]})
            if name == "liveChat/messages":
                chat_id = q.get("liveChatId") or ""
                if chat_id in self.chat_errors:
                    return self.chat_errors[chat_id]
                pages = self.chat_pages.get(chat_id) or []
                body = pages.pop(0) if pages else {"items": []}
                return httpx.Response(200, json={"pollingIntervalMillis": self.polling_ms,
                                                 "nextPageToken": f"page-{len(self.requests)}", **body})
        return httpx.Response(404, json={"error": {"message": f"fake google has no {request.method} {host}{path}"}})
