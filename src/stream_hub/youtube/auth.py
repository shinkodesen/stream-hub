"""Google OAuth for YouTube (loopback redirect, offline access) and token storage.

The user creates their own Google Cloud project with the YouTube Data API v3
enabled and a **Desktop app** OAuth client, enters the client ID (settings) and
client secret (write-only secret), then clicks Connect. Google sends the
browser back to ``http://localhost:{port}/auth/youtube/callback``; desktop
clients may use any loopback port without registering it.

The OAuth consent screen must be set to **In production**. In Testing mode
Google expires refresh tokens after 7 days, and the user would have to connect
again every week.

Tokens are stored as JSON in the secret store under ``youtube_tokens``. Access
tokens last an hour: they're refreshed shortly before expiry, and once on a
401. A rejected refresh clears the tokens and asks the user to connect again.
Disconnect revokes the refresh token at Google.

``STREAM_HUB_GOOGLE_AUTH_URL``, ``STREAM_HUB_GOOGLE_TOKEN_URL`` and
``STREAM_HUB_YOUTUBE_API_URL`` override the endpoints for testing.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from ..bus import EventBus
from ..config import Bootstrap
from ..connectors import AuthError
from ..secret_store import SecretStore
from ..settings import SettingsService
from .quota import COSTS, QuotaTracker

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
SCOPES: dict[str, str] = {SCOPE: "View your YouTube account (read only)"}

TOKENS_SECRET = "youtube_tokens"
CLIENT_SECRET = "youtube_client_secret"
STATE_TTL_SECONDS = 600
REFRESH_MARGIN_SECONDS = 120

TESTING_MODE_HINT = (
    "If this happens about a week after connecting, your OAuth consent screen is probably in Testing mode, "
    "where Google expires sign-ins after 7 days. Set it to In production in Google Cloud, then connect again."
)


def auth_url() -> str:
    return os.environ.get("STREAM_HUB_GOOGLE_AUTH_URL", "https://accounts.google.com/o/oauth2/v2/auth")


def token_base() -> str:
    return os.environ.get("STREAM_HUB_GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com").rstrip("/")


def api_base() -> str:
    return os.environ.get("STREAM_HUB_YOUTUBE_API_URL", "https://www.googleapis.com/youtube/v3").rstrip("/")


class QuotaExhausted(Exception):
    """The daily budget is used up, or Google says the project is out of quota."""


@dataclass
class YouTubeTokens:
    access_token: str
    refresh_token: str
    expires_at: float  # unix time
    channel_id: str
    channel_title: str = ""
    scopes: list[str] = field(default_factory=list)

    @property
    def missing_scopes(self) -> list[str]:
        return [s for s in SCOPES if s not in self.scopes]


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def error_reason(resp: httpx.Response) -> str:
    """Google's error reason, like quotaExceeded or liveChatEnded."""
    try:
        body = resp.json()
    except ValueError:
        return ""
    err = body.get("error")
    if isinstance(err, dict):
        for item in err.get("errors") or []:
            if item.get("reason"):
                return str(item["reason"])
        return str(err.get("status") or "")
    return str(err or "")


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return str(resp.status_code)
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or resp.status_code)
    return str(body.get("error_description") or err or resp.status_code)


class YouTubeAuth:
    def __init__(
        self, secrets_store: SecretStore, settings: SettingsService, bootstrap: Bootstrap, bus: EventBus,
        http: httpx.AsyncClient, quota: QuotaTracker,
    ) -> None:
        self.secrets = secrets_store
        self.settings = settings
        self.bootstrap = bootstrap
        self.bus = bus
        self.http = http
        self.quota = quota
        self._states: dict[str, tuple[float, str, str]] = {}  # state -> (created, page, PKCE verifier)
        self._refresh_lock = asyncio.Lock()
        self.last_error: str | None = None

    # ----- configuration ------------------------------------------------------

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.bootstrap.port}/auth/youtube/callback"

    def credentials(self) -> tuple[str, str] | None:
        client_id = self.settings.accounts.youtube_client_id.strip()
        client_secret = self.secrets.get(CLIENT_SECRET)
        if not client_id or not client_secret:
            return None
        return client_id, client_secret

    def tokens(self) -> YouTubeTokens | None:
        raw = self.secrets.get(TOKENS_SECRET)
        if not raw:
            return None
        try:
            return YouTubeTokens(**json.loads(raw))
        except (ValueError, TypeError):
            log.warning("Stored YouTube tokens are unreadable; connect YouTube again")
            return None

    async def _save(self, tokens: YouTubeTokens | None) -> None:
        if tokens is None:
            self.secrets.delete(TOKENS_SECRET)
        else:
            self.secrets.set(TOKENS_SECRET, json.dumps(asdict(tokens)))
        await self.bus.notify("youtube.auth", self.status())

    def status(self) -> dict[str, Any]:
        tokens = self.tokens()
        return {
            "configured": self.credentials() is not None,
            "client_id_set": bool(self.settings.accounts.youtube_client_id.strip()),
            "client_secret_set": self.secrets.get(CLIENT_SECRET) is not None,
            "connected": tokens is not None,
            "channel_id": tokens.channel_id if tokens else None,
            "channel_title": (tokens.channel_title or tokens.channel_id) if tokens else None,
            "missing_scopes": [{"scope": s, "label": SCOPES[s]} for s in tokens.missing_scopes] if tokens else [],
            "redirect_uri": self.redirect_uri,
            "scopes": [{"scope": s, "label": label} for s, label in SCOPES.items()],
            "error": self.last_error,
        }

    def save_client_json(self, data: dict[str, Any]) -> str:
        """Read the client ID and secret from the JSON file Google Cloud offers to download.

        Returns the client ID; the caller saves it to settings. The secret goes
        straight to the secret store.
        """
        section = data.get("installed") or data.get("web")
        if not isinstance(section, dict) or not section.get("client_id") or not section.get("client_secret"):
            raise AuthError("That isn't a Google OAuth client file. Download the JSON for your Desktop app client.")
        if "web" in data and "installed" not in data:
            raise AuthError("That's a Web application client. Create a Desktop app client instead.")
        self.secrets.set(CLIENT_SECRET, str(section["client_secret"]))
        return str(section["client_id"]).strip()

    # ----- authorization flow -------------------------------------------------

    def authorize_url(self, then: str = "settings") -> str:
        creds = self.credentials()
        if creds is None:
            raise AuthError("Enter your Google client ID and client secret first")
        now = time.monotonic()
        self._states = {s: v for s, v in self._states.items() if now - v[0] < STATE_TTL_SECONDS}
        state = secrets.token_urlsafe(24)
        verifier, challenge = _pkce()
        self._states[state] = (now, then, verifier)
        query = urlencode(
            {
                "client_id": creds[0],
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "state": state,
                "access_type": "offline",  # a refresh token
                "prompt": "consent select_account",  # always return one, and let the user pick the channel
                "include_granted_scopes": "true",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{auth_url()}?{query}"

    def page_for(self, state: str | None) -> str:
        return self._states.get(state or "", (0.0, "settings", ""))[1]

    async def complete(self, code: str, state: str) -> YouTubeTokens:
        started, _, verifier = self._states.pop(state, (None, "", ""))
        if started is None or time.monotonic() - started > STATE_TTL_SECONDS:
            raise AuthError("This sign-in link expired or didn't come from Stream Hub. Click Connect again.")
        creds = self.credentials()
        if creds is None:
            raise AuthError("Enter your Google client ID and client secret first")
        resp = await self.http.post(
            f"{token_base()}/token",
            data={
                "client_id": creds[0],
                "client_secret": creds[1],
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": self.redirect_uri,
            },
        )
        if resp.status_code != 200:
            raise AuthError(f"Google rejected the sign-in: {_message(resp)}")
        body = resp.json()
        scopes = str(body.get("scope") or "").split()
        if SCOPE not in scopes:
            raise AuthError(
                "Google didn't grant permission to view your YouTube account. "
                "Click Connect again and tick the YouTube permission."
            )
        if not body.get("refresh_token"):
            raise AuthError("Google didn't return a refresh token. Click Connect again.")
        tokens = YouTubeTokens(
            access_token=body["access_token"],
            refresh_token=body["refresh_token"],
            expires_at=time.time() + float(body.get("expires_in") or 3600),
            channel_id="",
            scopes=scopes,
        )
        channel = await self._my_channel(tokens.access_token)
        if channel is None:
            await self._revoke(tokens.refresh_token)
            raise AuthError(
                "That Google account has no YouTube channel. Click Connect again and pick the account or "
                "brand account that owns your channel."
            )
        tokens.channel_id = channel["id"]
        tokens.channel_title = (channel.get("snippet") or {}).get("title") or ""
        self.last_error = None
        await self._save(tokens)
        log.info("Connected YouTube channel %s", tokens.channel_title or tokens.channel_id)
        return tokens

    async def _my_channel(self, access_token: str) -> dict[str, Any] | None:
        await self.quota.spend(COSTS["channels.list"])
        resp = await self.http.get(
            f"{api_base()}/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if resp.status_code != 200:
            raise AuthError(f"Couldn't read your YouTube channel: {_message(resp)}")
        items = resp.json().get("items") or []
        return items[0] if items else None

    # ----- using and maintaining tokens ---------------------------------------

    def require(self) -> tuple[tuple[str, str], YouTubeTokens]:
        creds = self.credentials()
        if creds is None:
            raise AuthError("Enter your Google client ID and client secret")
        tokens = self.tokens()
        if tokens is None:
            raise AuthError("Connect your YouTube account")
        return creds, tokens

    async def refresh(self, stale_access_token: str | None = None) -> YouTubeTokens:
        async with self._refresh_lock:
            creds, tokens = self.require()
            if stale_access_token is not None and tokens.access_token != stale_access_token:
                return tokens  # another caller already refreshed
            resp = await self.http.post(
                f"{token_base()}/token",
                data={
                    "client_id": creds[0],
                    "client_secret": creds[1],
                    "grant_type": "refresh_token",
                    "refresh_token": tokens.refresh_token,
                },
            )
            if resp.status_code in (400, 401):
                reason = _message(resp)
                self.last_error = f"YouTube sign-in expired or was revoked ({reason}). Connect again. {TESTING_MODE_HINT}"
                await self._save(None)
                raise AuthError(self.last_error)
            resp.raise_for_status()
            body = resp.json()
            tokens.access_token = body["access_token"]
            tokens.expires_at = time.time() + float(body.get("expires_in") or 3600)
            tokens.refresh_token = body.get("refresh_token") or tokens.refresh_token
            if body.get("scope"):
                tokens.scopes = str(body["scope"]).split()
            self.secrets.set(TOKENS_SECRET, json.dumps(asdict(tokens)))
            log.info("Refreshed YouTube token")
            return tokens

    async def fresh_tokens(self) -> YouTubeTokens:
        _, tokens = self.require()
        if tokens.expires_at - time.time() < REFRESH_MARGIN_SECONDS:
            tokens = await self.refresh(tokens.access_token)
        return tokens

    async def api(self, method_name: str, path: str, params: dict[str, Any]) -> httpx.Response:
        """A YouTube Data API GET as the connected channel.

        Counts the call's quota cost first, refreshes once on 401, and raises
        QuotaExhausted when the budget is used up or Google reports quotaExceeded.
        """
        cost = COSTS[method_name]
        tokens = await self.fresh_tokens()
        for attempt in (1, 2):
            if not await self.quota.can_spend(cost):
                raise QuotaExhausted("Today's YouTube quota budget is used up")
            await self.quota.spend(cost)
            resp = await self.http.get(
                f"{api_base()}{path}", params=params, headers={"Authorization": f"Bearer {tokens.access_token}"}
            )
            if resp.status_code == 401 and attempt == 1:
                tokens = await self.refresh(tokens.access_token)
                continue
            if resp.status_code == 403 and error_reason(resp) in ("quotaExceeded", "dailyLimitExceeded"):
                await self.quota.mark_exhausted()
                raise QuotaExhausted("Google says your project's YouTube quota is used up for today")
            if resp.status_code in (401, 403) and error_reason(resp) in (
                "insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "authError", "UNAUTHENTICATED",
            ):
                raise AuthError("YouTube rejected the sign-in. Connect YouTube again.")
            return resp
        raise AssertionError("unreachable")

    async def _revoke(self, token: str) -> None:
        try:
            await self.http.post(f"{token_base()}/revoke", data={"token": token})
        except httpx.HTTPError as exc:
            log.warning("Couldn't revoke the YouTube token: %s", exc)

    async def disconnect(self) -> None:
        tokens = self.tokens()
        if tokens is not None:
            # Revoking the refresh token also revokes its access tokens.
            await self._revoke(tokens.refresh_token)
        self.last_error = None
        await self._save(None)
        log.info("Disconnected YouTube")
