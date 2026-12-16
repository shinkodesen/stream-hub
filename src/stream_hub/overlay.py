"""What the OBS overlay may see.

The overlay feed (``/ws/overlay``) goes into browser sources that are shown on
stream, so it gets a filtered view of the bus:

- ``event`` messages only for audience-facing kinds from Twitch and YouTube.
  Never your voice transcript, markers, connector status, OBS state or settings.
- ``live`` messages (per-platform live state with start times) instead of the
  dashboard's ``live_state`` notice.
- ``badges`` messages when the Twitch badge images change.
- ``sound`` messages ({id, file, url, volume}) when a deck button plays a sound.
- Everything else is dropped.

Anything not listed here stays private: a new event kind or notice is hidden
from the overlay until it is added on purpose.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .models import EventKind, Platform, iso

if TYPE_CHECKING:
    from .app import Hub

PUBLIC_KINDS: frozenset[str] = frozenset(
    k.value
    for k in (
        EventKind.CHAT,
        EventKind.CHAT_NOTICE,
        EventKind.CHAT_DELETE,
        EventKind.CHAT_CLEAR,
        EventKind.FOLLOW,
        EventKind.SUBSCRIBE,
        EventKind.RESUB,
        EventKind.GIFT_SUBS,
        EventKind.CHEER,
        EventKind.RAID,
        EventKind.REDEMPTION,
        EventKind.MEMBER,
        EventKind.MEMBER_MILESTONE,
        EventKind.GIFT_MEMBERS,
        EventKind.SUPERCHAT,
        EventKind.SUPERSTICKER,
    )
)

PUBLIC_PLATFORMS: frozenset[str] = frozenset(
    p.value for p in (Platform.TWITCH, Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL)
)

# Bumped when the overlay message format changes in a way widgets must notice.
PROTOCOL = 1


def is_public_event(data: dict[str, Any]) -> bool:
    return data.get("kind") in PUBLIC_KINDS and data.get("platform") in PUBLIC_PLATFORMS


def live_info(hub: Hub) -> dict[str, Any]:
    """Live state for the overlay: which platforms are live, and since when (for uptime)."""
    sessions = hub.sessions
    platforms: dict[str, dict[str, Any]] = {}
    for name in sorted(PUBLIC_PLATFORMS):
        since = sessions.live.get(Platform(name))
        platforms[name] = {"live": since is not None, "since": iso(since) if since else None}
    started = sessions.session_started_at
    return {"platforms": platforms, "session_started_at": iso(started) if started else None}


def snapshot(hub: Hub) -> dict[str, Any]:
    """The ``hello`` an overlay page gets on connect. It never contains events,
    so a page that connects or reconnects has nothing to replay as alerts."""
    from . import __version__

    return {
        "version": __version__,
        "protocol": PROTOCOL,
        "live": live_info(hub),
        "badges": {"twitch": hub.twitch.badges.images},
    }


def to_overlay(message: dict[str, Any], hub: Hub) -> dict[str, Any] | None:
    """Turn a bus message into an overlay message, or None if the overlay must not see it."""
    kind = message.get("type")
    if kind == "event":
        data = message.get("data") or {}
        return message if is_public_event(data) else None
    if kind == "live_state":
        return {"type": "live", "data": live_info(hub)}
    if kind == "overlay.sound":  # a deck button: the sound widget plays it
        return {"type": "sound", "data": message.get("data") or {}}
    if kind == "twitch.badges":
        return {"type": "badges", "data": {"twitch": (message.get("data") or {}).get("images") or {}}}
    return None
