"""Secret storage. Production uses Windows Credential Manager via keyring.

Secrets are never written to SQLite, logs, or sent to the browser (the one
exception is revealing the LAN token to a loopback client so it can be shared).
"""

from __future__ import annotations

import secrets
from typing import Protocol

import keyring
import keyring.errors

SERVICE_NAME = "stream-hub"

# Secrets the app knows about, with display labels. Later phases add more
# (Twitch/YouTube tokens and client secrets, OBS and Streamer.bot passwords).
KNOWN_SECRETS: dict[str, str] = {
    "lan_token": "LAN access token",
    "twitch_client_secret": "Twitch client secret",
    "streamerbot_password": "Streamer.bot password",
    "youtube_client_secret": "Google client secret",
    "obs_password": "OBS WebSocket password",
}

# Stored by the app itself, never settable or readable through the API.
INTERNAL_SECRETS = ("twitch_tokens", "youtube_tokens")


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...


class KeyringSecretStore:
    def __init__(self, service: str = SERVICE_NAME) -> None:
        self.service = service

    def get(self, name: str) -> str | None:
        return keyring.get_password(self.service, name)

    def set(self, name: str, value: str) -> None:
        keyring.set_password(self.service, name, value)

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(self.service, name)
        except keyring.errors.PasswordDeleteError:
            pass


class MemorySecretStore:
    """In-memory store for tests."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self._data.get(name)

    def set(self, name: str, value: str) -> None:
        self._data[name] = value

    def delete(self, name: str) -> None:
        self._data.pop(name, None)


def secret_status(store: SecretStore) -> dict[str, dict[str, object]]:
    return {
        name: {"label": label, "set": store.get(name) is not None}
        for name, label in KNOWN_SECRETS.items()
    }


def ensure_lan_token(store: SecretStore) -> str:
    token = store.get("lan_token")
    if not token:
        token = regenerate_lan_token(store)
    return token


def regenerate_lan_token(store: SecretStore) -> str:
    token = secrets.token_urlsafe(24)
    store.set("lan_token", token)
    return token
