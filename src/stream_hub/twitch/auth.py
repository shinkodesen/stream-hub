"""Twitch OAuth (Authorization Code flow) and token storage.

The user registers their own app at dev.twitch.tv/console/apps with the
redirect URI ``http://localhost:{port}/auth/twitch/callback``, enters the
client ID (settings) and client secret (write-only secret), then clicks
Connect. Tokens are stored as JSON in the secret store under
``twitch_tokens``, never in SQLite or sent to the browser.

Twitch requires validating tokens hourly; a 401 from Helix triggers one
refresh and retry. A refresh that's rejected clears the tokens, and the user
has to connect again.

``STREAM_HUB_TWITCH_AUTH_URL`` and ``STREAM_HUB_TWITCH_API_URL`` override the
endpoints, e.g. to point at the Twitch CLI mock server.
"""

from __future__ import annotations

import asyncio
import contextlib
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

log = logging.getLogger(__name__)

SCOPES: dict[str, str] = {
    "user:read:chat": "Read chat",
    "moderator:read:followers": "Follows",
    "channel:read:subscriptions": "Subs and gift subs",
    "bits:read": "Cheers",
    "channel:read:redemptions": "Channel point redemptions",
}

TOKENS_SECRET = "twitch_tokens"
STATE_TTL_SECONDS = 600
VALIDATE_INTERVAL_SECONDS = 3600


def auth_base() -> str:
    return os.environ.get("STREAM_HUB_TWITCH_AUTH_URL", "https://id.twitch.tv/oauth2").rstrip("/")


def api_base() -> str:
    return os.environ.get("STREAM_HUB_TWITCH_API_URL", "https://api.twitch.tv/helix").rstrip("/")


@dataclass
class TwitchTokens:
    access_token: str
    refresh_token: str
    user_id: str
    login: str
    display_name: str = ""
    scopes: list[str] = field(default_factory=list)

    @property
    def missing_scopes(self) -> list[str]:
        return [s for s in SCOPES if s not in self.scopes]


class TwitchAuth:
    def __init__(
        self, secrets_store: SecretStore, settings: SettingsService, bootstrap: Bootstrap, bus: EventBus,
        http: httpx.AsyncClient,
    ) -> None:
        self.secrets = secrets_store
        self.settings = settings
        self.bootstrap = bootstrap
        self.bus = bus
        self.http = http
        self._states: dict[str, tuple[float, str]] = {}  # state -> (created, page to return to)
        self._refresh_lock = asyncio.Lock()
        self._validator: asyncio.Task[None] | None = None
        self.last_error: str | None = None

    # ----- configuration ------------------------------------------------------

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.bootstrap.port}/auth/twitch/callback"

    def credentials(self) -> tuple[str, str] | None:
        client_id = self.settings.accounts.twitch_client_id.strip()
        client_secret = self.secrets.get("twitch_client_secret")
        if not client_id or not client_secret:
            return None
        return client_id, client_secret

    def tokens(self) -> TwitchTokens | None:
        raw = self.secrets.get(TOKENS_SECRET)
        if not raw:
            return None
        try:
            return TwitchTokens(**json.loads(raw))
        except (ValueError, TypeError):
            log.warning("Stored Twitch tokens are unreadable; connect Twitch again")
            return None

    async def _save(self, tokens: TwitchTokens | None) -> None:
        if tokens is None:
            self.secrets.delete(TOKENS_SECRET)
        else:
            self.secrets.set(TOKENS_SECRET, json.dumps(asdict(tokens)))
        await self.bus.notify("twitch.auth", self.status())

    def status(self) -> dict[str, Any]:
        tokens = self.tokens()
        return {
            "configured": self.credentials() is not None,
            "client_id_set": bool(self.settings.accounts.twitch_client_id.strip()),
            "client_secret_set": self.secrets.get("twitch_client_secret") is not None,
            "connected": tokens is not None,
            "login": tokens.login if tokens else None,
            "display_name": (tokens.display_name or tokens.login) if tokens else None,
            "user_id": tokens.user_id if tokens else None,
            "missing_scopes": [{"scope": s, "label": SCOPES[s]} for s in tokens.missing_scopes] if tokens else [],
            "redirect_uri": self.redirect_uri,
            "scopes": [{"scope": s, "label": label} for s, label in SCOPES.items()],
            "error": self.last_error,
        }

    # ----- authorization flow -------------------------------------------------

    def authorize_url(self, then: str = "settings") -> str:
        creds = self.credentials()
        if creds is None:
            raise AuthError("Enter your Twitch client ID and client secret first")
        now = time.monotonic()
        self._states = {s: v for s, v in self._states.items() if now - v[0] < STATE_TTL_SECONDS}
        state = secrets.token_urlsafe(24)
        self._states[state] = (now, then)
        query = urlencode(
            {
                "client_id": creds[0],
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "state": state,
                "force_verify": "true",  # lets the user pick the right account
            }
        )
        return f"{auth_base()}/authorize?{query}"

    def page_for(self, state: str | None) -> str:
        """The page the sign-in started from, for the redirect back."""
        return self._states.get(state or "", (0.0, "settings"))[1]

    async def complete(self, code: str, state: str) -> TwitchTokens:
        """Exchange the callback's code for tokens and store them."""
        started = self._states.pop(state, (None, ""))[0]
        if started is None or time.monotonic() - started > STATE_TTL_SECONDS:
            raise AuthError("This sign-in link expired or didn't come from Stream Hub. Click Connect again.")
        creds = self.credentials()
        if creds is None:
            raise AuthError("Enter your Twitch client ID and client secret first")
        resp = await self.http.post(
            f"{auth_base()}/token",
            data={
                "client_id": creds[0],
                "client_secret": creds[1],
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": self.redirect_uri,
            },
        )
        if resp.status_code != 200:
            raise AuthError(f"Twitch rejected the sign-in: {_message(resp)}")
        body = resp.json()
        tokens = await self._identify(body["access_token"], body.get("refresh_token", ""), creds[0])
        self.last_error = None
        await self._save(tokens)
        log.info("Connected Twitch as %s", tokens.login)
        return tokens

    async def _identify(self, access_token: str, refresh_token: str, client_id: str) -> TwitchTokens:
        info = await self._validate_token(access_token)
        if info is None:
            raise AuthError("Twitch returned a token that doesn't validate")
        display_name = info["login"]
        resp = await self.http.get(
            f"{api_base()}/users",
            headers={"Authorization": f"Bearer {access_token}", "Client-Id": client_id},
        )
        if resp.status_code == 200 and resp.json().get("data"):
            display_name = resp.json()["data"][0].get("display_name") or display_name
        return TwitchTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            user_id=info["user_id"],
            login=info["login"],
            display_name=display_name,
            scopes=list(info.get("scopes") or []),
        )

    async def _validate_token(self, access_token: str) -> dict[str, Any] | None:
        resp = await self.http.get(f"{auth_base()}/validate", headers={"Authorization": f"OAuth {access_token}"})
        if resp.status_code == 401:
            return None
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]

    # ----- using and maintaining tokens ---------------------------------------

    def require(self) -> tuple[str, TwitchTokens]:
        """Client ID and tokens, or AuthError explaining what's missing."""
        creds = self.credentials()
        if creds is None:
            raise AuthError("Enter your Twitch client ID and client secret")
        tokens = self.tokens()
        if tokens is None:
            raise AuthError("Connect your Twitch account")
        return creds[0], tokens

    async def refresh(self, stale_access_token: str | None = None) -> TwitchTokens:
        async with self._refresh_lock:
            client_id, tokens = self.require()
            if stale_access_token is not None and tokens.access_token != stale_access_token:
                return tokens  # another caller already refreshed
            creds = self.credentials()
            assert creds is not None
            resp = await self.http.post(
                f"{auth_base()}/token",
                data={
                    "client_id": client_id,
                    "client_secret": creds[1],
                    "grant_type": "refresh_token",
                    "refresh_token": tokens.refresh_token,
                },
            )
            if resp.status_code in (400, 401):
                self.last_error = "Twitch sign-in expired or was revoked. Connect again."
                await self._save(None)
                raise AuthError(self.last_error)
            resp.raise_for_status()
            body = resp.json()
            tokens.access_token = body["access_token"]
            tokens.refresh_token = body.get("refresh_token") or tokens.refresh_token
            tokens.scopes = list(body.get("scope") or tokens.scopes)
            self.secrets.set(TOKENS_SECRET, json.dumps(asdict(tokens)))
            log.info("Refreshed Twitch token")
            return tokens

    async def validate(self) -> bool:
        """Hourly check Twitch requires. Refreshes an expired token."""
        try:
            _, tokens = self.require()
        except AuthError:
            return False
        if await self._validate_token(tokens.access_token) is not None:
            return True
        await self.refresh(tokens.access_token)
        return True

    async def helix(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Helix request as the connected user, refreshing once on 401."""
        client_id, tokens = self.require()
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {tokens.access_token}", "Client-Id": client_id}
            resp = await self.http.request(method, f"{api_base()}{path}", headers=headers, **kwargs)
            if resp.status_code != 401 or attempt == 2:
                return resp
            tokens = await self.refresh(tokens.access_token)
        raise AssertionError("unreachable")

    async def disconnect(self) -> None:
        tokens = self.tokens()
        creds = self.credentials()
        if tokens is not None and creds is not None:
            try:
                await self.http.post(
                    f"{auth_base()}/revoke", data={"client_id": creds[0], "token": tokens.access_token}
                )
            except httpx.HTTPError as exc:
                log.warning("Couldn't revoke the Twitch token: %s", exc)
        self.last_error = None
        await self._save(None)
        log.info("Disconnected Twitch")

    # ----- hourly validation --------------------------------------------------

    async def start(self) -> None:
        if self._validator is None:
            self._validator = asyncio.create_task(self._validate_loop(), name="twitch-validate")

    async def stop(self) -> None:
        if self._validator is not None:
            self._validator.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._validator
            self._validator = None

    async def _validate_loop(self) -> None:
        while True:
            try:
                await self.validate()
            except AuthError as exc:
                log.warning("Twitch: %s", exc)
            except httpx.HTTPError as exc:
                log.warning("Couldn't validate the Twitch token: %s", exc)
            await asyncio.sleep(VALIDATE_INTERVAL_SECONDS)


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        return str(body.get("message") or body.get("error") or resp.status_code)
    except ValueError:
        return str(resp.status_code)
