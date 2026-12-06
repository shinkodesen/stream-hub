"""Streamer.bot WebSocket client: outgoing chat as the bot account.

Streamer.bot sends ``Hello`` on connect, with an authentication challenge
and salt when its WebSocket server requires a password:

    secret = base64(sha256(password + salt))
    auth   = base64(sha256(secret + challenge))

Requests carry an ``id`` that the response echoes. Replies are sent by
running the user's send-chat action (``DoAction``) once per platform with
the arguments ``message`` and ``platform``.

``STREAM_HUB_STREAMERBOT_URL`` overrides the address (used by the tests).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
from typing import Any
from uuid import uuid4

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from ..bus import EventBus
from ..secret_store import SecretStore
from ..settings import SettingsService
from ..status import StatusRegistry
from .base import AuthError, Connector

REQUEST_TIMEOUT_SECONDS = 10.0


class StreamerbotError(Exception):
    """A request failed; the message is shown to the user."""


def auth_response(password: str, salt: str, challenge: str) -> str:
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


class StreamerbotConnector(Connector):
    name = "streamerbot"
    watches = ("streamerbot",)

    def __init__(self, bus: EventBus, status: StatusRegistry, settings: SettingsService, secrets: SecretStore) -> None:
        super().__init__(bus, status)
        self.settings = settings
        self.secrets = secrets
        self._ws: ClientConnection | None = None
        self._ready = False  # connected, authenticated and actions loaded
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.info: dict[str, Any] = {}
        self.actions: list[dict[str, Any]] = []
        bus.on_notice("secret.changed", self._on_secret_changed)

    @property
    def url(self) -> str:
        override = os.environ.get("STREAM_HUB_STREAMERBOT_URL")
        if override:
            return override
        cfg = self.settings.streamerbot
        return f"ws://{cfg.host}:{cfg.port}{cfg.endpoint}"

    @property
    def is_connected(self) -> bool:
        return self._ready

    def configured(self) -> str | None:
        if not self.settings.streamerbot.enabled:
            return "Turned off in Settings, Streamer.bot"
        return None

    async def _on_secret_changed(self, data: dict[str, Any]) -> None:
        if data.get("name") == "streamerbot_password":
            self.request_restart()

    # ----- connection -------------------------------------------------------

    async def run(self) -> None:
        try:
            ws = await connect(self.url, max_size=2**22, open_timeout=5)
        except OSError as exc:
            raise ConnectionError(f"Can't reach Streamer.bot at {self.url}. Is its WebSocket server on?") from exc
        reader: asyncio.Task[None] | None = None
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if hello.get("request") != "Hello":
                raise ConnectionError("That doesn't look like Streamer.bot's WebSocket server")
            self.info = hello.get("info") or {}
            self._ws = ws
            reader = asyncio.create_task(self._read(ws), name="streamerbot-reader")
            if hello.get("authentication"):
                await self._authenticate(hello["authentication"])
            await self.refresh_actions()
            self._ready = True
            await self.connected(self.detail())
            await reader
        finally:
            self._ws = None
            self._ready = False
            if reader is not None:
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await reader
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(StreamerbotError("Streamer.bot disconnected"))
            self._pending.clear()
            with contextlib.suppress(Exception):
                await ws.close()

    async def _authenticate(self, auth: dict[str, Any]) -> None:
        password = self.secrets.get("streamerbot_password")
        if not password:
            raise AuthError("Streamer.bot asks for a password. Enter it in Settings, Streamer.bot.")
        try:
            await self.request(
                "Authenticate", authentication=auth_response(password, auth.get("salt", ""), auth.get("challenge", ""))
            )
        except StreamerbotError as exc:
            raise AuthError("Streamer.bot rejected the password. Check it in Settings, Streamer.bot.") from exc

    async def _read(self, ws: ClientConnection) -> None:
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                fut = self._pending.pop(str(msg.get("id")), None) if "id" in msg else None
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except ConnectionClosed:
            pass
        raise ConnectionError("Streamer.bot closed the connection")

    def detail(self) -> str:
        version = self.info.get("version")
        detail = f"Connected to Streamer.bot {version}" if version else "Connected to Streamer.bot"
        if self.find_action(self.settings.streamerbot.send_action) is None:
            detail += f'. No action named "{self.settings.streamerbot.send_action}", so replies can\'t be sent'
        return detail

    # ----- requests ---------------------------------------------------------

    async def request(self, request: str, **fields: Any) -> dict[str, Any]:
        ws = self._ws
        if ws is None:
            raise StreamerbotError("Streamer.bot isn't connected")
        request_id = uuid4().hex
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        try:
            await ws.send(json.dumps({"request": request, "id": request_id, **fields}))
            response = await asyncio.wait_for(fut, timeout=REQUEST_TIMEOUT_SECONDS)
        except TimeoutError:
            raise StreamerbotError(f"Streamer.bot didn't answer {request}") from None
        except ConnectionClosed:
            raise StreamerbotError("Streamer.bot disconnected") from None
        finally:
            self._pending.pop(request_id, None)
        if response.get("status") not in (None, "ok"):
            raise StreamerbotError(str(response.get("error") or f"{request} failed"))
        return response

    async def refresh_actions(self) -> list[dict[str, Any]]:
        response = await self.request("GetActions")
        self.actions = [
            {"id": a.get("id"), "name": a.get("name", ""), "group": a.get("group") or "", "enabled": a.get("enabled", True)}
            for a in response.get("actions") or []
        ]
        return self.actions

    def find_action(self, name: str) -> dict[str, Any] | None:
        wanted = name.strip().lower()
        return next((a for a in self.actions if a["name"].strip().lower() == wanted), None)

    async def send_chat(self, message: str, platforms: list[str]) -> None:
        name = self.settings.streamerbot.send_action
        action = self.find_action(name)
        if action is None:
            await self.refresh_actions()  # it may have been added since we connected
            action = self.find_action(name)
            await self.connected(self.detail())
        if action is None:
            raise StreamerbotError(f'Streamer.bot has no action named "{name}". Create it, or change the name in Settings.')
        if not action["enabled"]:
            raise StreamerbotError(f'The Streamer.bot action "{action["name"]}" is turned off')
        for platform in platforms:
            await self.request(
                "DoAction", action={"id": action["id"]}, args={"message": message, "platform": platform}
            )
