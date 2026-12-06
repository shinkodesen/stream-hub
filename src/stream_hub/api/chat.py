"""Outgoing chat through Streamer.bot, and Streamer.bot setup helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..connectors.streamerbot import StreamerbotError
from ..models import Platform
from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api")

REPLY_PLATFORMS = (Platform.TWITCH, Platform.YOUTUBE)


class ChatSend(BaseModel):
    message: str = Field(..., max_length=500)
    target: Literal["live", "twitch", "youtube"] | None = None


def resolve_targets(hub: Hub, target: str) -> list[str]:
    if target != "live":
        return [target]
    live = [p.value for p in REPLY_PLATFORMS if p in hub.sessions.live]
    if live:
        return live
    if hub.settings.platforms.twitch_enabled:
        return [Platform.TWITCH.value]  # not live anywhere: chat still happens on Twitch
    raise HTTPException(409, "You're not live anywhere. Pick a platform to reply to.")


@router.post("/chat/send")
async def send_chat(body: ChatSend, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    message = " ".join(body.message.split())
    if not message:
        raise HTTPException(422, "Type a message first")
    if not hub.streamerbot.is_connected:
        raise HTTPException(503, "Streamer.bot isn't connected, so replies can't be sent")
    targets = resolve_targets(hub, body.target or hub.settings.streamerbot.default_reply_target)
    try:
        await hub.streamerbot.send_chat(message, targets)
    except StreamerbotError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"ok": True, "platforms": targets}


@router.get("/streamerbot")
async def streamerbot_info(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    sb = hub.streamerbot
    action_name = hub.settings.streamerbot.send_action
    return {
        "connected": sb.is_connected,
        "url": sb.url,
        "version": sb.info.get("version"),
        "send_action": action_name,
        "send_action_found": sb.find_action(action_name) is not None if sb.is_connected else None,
        "actions": sb.actions if sb.is_connected else [],
    }


@router.post("/streamerbot/refresh")
async def streamerbot_refresh(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Reload the action list (e.g. after creating the send-chat action)."""
    if not hub.streamerbot.is_connected:
        await hub.streamerbot.restart()
        raise HTTPException(503, "Streamer.bot isn't connected. Trying again now.")
    try:
        await hub.streamerbot.refresh_actions()
    except StreamerbotError as exc:
        raise HTTPException(502, str(exc)) from None
    await hub.streamerbot.connected(hub.streamerbot.detail())
    return await streamerbot_info(hub)
