"""Hub commands shared by the REST API and the Touch Portal plugin.

OBS commands live in ``obs_commands.py``. These are the rest of what a deck
button can do: send chat through Streamer.bot, run any Streamer.bot action,
and mark a timestamp on the session timeline.

Failures raise ``CommandError`` with an HTTP-style status, like
``ObsCommandError``: 404 unknown action, 409 not possible now, 422 bad input,
502 Streamer.bot refused or didn't answer, 503 not connected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from .connectors.streamerbot import StreamerbotError
from .models import EventKind, HubEvent, Platform

if TYPE_CHECKING:
    from .app import Hub

MAX_CHAT_LENGTH = 500
MAX_MARKER_LENGTH = 200


class CommandError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class HubCommands:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub

    async def send_chat(self, message: str, target: str | None = None) -> dict[str, Any]:
        """Send a chat message as the bot through Streamer.bot (same rules as the reply box)."""
        from .api.chat import resolve_targets  # the reply box's "live" rules

        text = " ".join((message or "").split())
        if not text:
            raise CommandError(422, "Type a message first")
        if len(text) > MAX_CHAT_LENGTH:
            raise CommandError(422, f"Messages are limited to {MAX_CHAT_LENGTH} characters")
        sb = self.hub.streamerbot
        if not sb.is_connected:
            raise CommandError(503, "Streamer.bot isn't connected, so chat can't be sent")
        wanted = target or self.hub.settings.streamerbot.default_reply_target
        if wanted not in ("live", "twitch", "youtube"):
            raise CommandError(422, f'Unknown chat target "{wanted}"')
        try:
            targets = resolve_targets(self.hub, wanted)
        except HTTPException as exc:
            raise CommandError(exc.status_code, str(exc.detail)) from None
        try:
            await sb.send_chat(text, targets)
        except StreamerbotError as exc:
            raise CommandError(502, str(exc)) from None
        return {"platforms": targets}

    async def run_action(
        self, name: str | None = None, action_id: str | None = None, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run a Streamer.bot action by id or name (case-insensitive)."""
        sb = self.hub.streamerbot
        if not sb.is_connected:
            raise CommandError(503, "Streamer.bot isn't connected")
        if not (action_id or (name and name.strip())):
            raise CommandError(422, "Name the Streamer.bot action to run")
        action = self._find(action_id, name)
        if action is None:
            try:
                await sb.refresh_actions()  # it may have been added since we connected
            except StreamerbotError as exc:
                raise CommandError(502, str(exc)) from None
            action = self._find(action_id, name)
        if action is None:
            raise CommandError(404, f'Streamer.bot has no action named "{action_id or name}"')
        if not action.get("enabled", True):
            raise CommandError(409, f'The Streamer.bot action "{action["name"]}" is turned off')
        try:
            await sb.request("DoAction", action={"id": action["id"]}, args=args or {})
        except StreamerbotError as exc:
            raise CommandError(502, str(exc)) from None
        return {"action": action["name"], "id": action["id"]}

    def _find(self, action_id: str | None, name: str | None) -> dict[str, Any] | None:
        sb = self.hub.streamerbot
        if action_id:
            return next((a for a in sb.actions if a["id"] == action_id), None)
        return sb.find_action(name or "")

    async def mark(self, label: str = "", source: str = "api") -> dict[str, Any]:
        """Store a timestamp marker. It shows in the feed and on the session timeline."""
        text = " ".join((label or "").split())[:MAX_MARKER_LENGTH]
        event = HubEvent(platform=Platform.HUB, kind=EventKind.MARKER, payload={"label": text, "source": source})
        await self.hub.bus.publish(event)
        return {"id": event.id, "ts": event.model_dump(mode="json")["ts"], "label": text,
                "session_id": event.session_id}
