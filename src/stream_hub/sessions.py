"""Per-platform live state and stream sessions.

A session starts when the first platform goes live and ends when the last one
goes offline. Every event published while a session is open gets its id.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from .bus import EventBus
from .db import Database
from .models import EventKind, HubEvent, Platform, iso

log = logging.getLogger(__name__)

TRACKED_PLATFORMS = (Platform.TWITCH, Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL)


class SessionManager:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self.db = db
        self.bus = bus
        self.live: dict[Platform, datetime] = {}
        self.session_id: int | None = None
        self.session_started_at: datetime | None = None

    async def start(self) -> None:
        closed = await self.db.close_open_sessions()
        if closed:
            log.info("Closed %d session(s) left open by a previous run", closed)

    def snapshot(self) -> dict[str, Any]:
        return {
            "platforms": {p.value: p in self.live for p in TRACKED_PLATFORMS},
            "session_id": self.session_id,
            "session_started_at": iso(self.session_started_at) if self.session_started_at else None,
        }

    async def process(self, event: HubEvent) -> None:
        """Bus processor: update live state on stream_state events, tag events with the session."""
        if event.kind == EventKind.STREAM_STATE and event.platform in TRACKED_PLATFORMS:
            event.session_id = await self._handle_stream_state(event)
        else:
            event.session_id = self.session_id

    async def _handle_stream_state(self, event: HubEvent) -> int | None:
        """Apply a live/offline change. Returns the session id the event belongs to."""
        live = bool(event.payload.get("live"))
        platform = event.platform

        if live and platform not in self.live:
            self.live[platform] = event.ts
            if self.session_id is None:
                self.session_id = await self.db.create_session(iso(event.ts))
                self.session_started_at = event.ts
                log.info("Session %d started (%s went live)", self.session_id, platform)
            await self.db.set_platform_started(self.session_id, platform, iso(event.ts))
            await self.bus.notify("live_state", self.snapshot())
            return self.session_id

        if not live and platform in self.live:
            del self.live[platform]
            current = self.session_id
            if not self.live and current is not None:
                # Last platform went offline: end the session. The offline event
                # itself still belongs to the session that just ended.
                await self.db.end_session(current, iso(event.ts))
                log.info("Session %d ended", current)
                self.session_id = None
                self.session_started_at = None
            await self.bus.notify("live_state", self.snapshot())
            return current

        return self.session_id
