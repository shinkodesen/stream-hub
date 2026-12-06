"""Per-platform live state and stream sessions.

A session starts when the first platform goes live and ends when the last one
goes offline. Every event published while a session is open gets its id.

Restarts: live state is saved in the database with a heartbeat every minute.
If Stream Hub comes back within the resume window, the open session continues
and its platforms are marked unconfirmed. A platform confirms by reporting
live again (connectors do this when they connect). Platforms that don't
confirm within the window are taken offline as of their last heartbeat.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from .bus import EventBus
from .db import Database
from .models import EventKind, HubEvent, Platform, iso, parse_iso, utcnow

log = logging.getLogger(__name__)

TRACKED_PLATFORMS = (Platform.TWITCH, Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL)
HEARTBEAT_SECONDS = 60


class SessionManager:
    def __init__(
        self,
        db: Database,
        bus: EventBus,
        resume_window: Callable[[], timedelta] = lambda: timedelta(minutes=15),
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        self.db = db
        self.bus = bus
        self.resume_window = resume_window
        self.heartbeat_seconds = heartbeat_seconds
        self.live: dict[Platform, datetime] = {}
        self.unconfirmed: set[Platform] = set()
        self.session_id: int | None = None
        self.session_started_at: datetime | None = None
        self._saved_heartbeats: dict[Platform, datetime] = {}  # from the previous run
        self._tasks: list[asyncio.Task[None]] = []

    # ----- lifecycle --------------------------------------------------------

    async def start(self) -> None:
        open_session = await self.db.get_open_session()
        saved = await self.db.load_live_state()
        last_seen = max((parse_iso(v["heartbeat_at"]) for v in saved.values()), default=None)
        window = self.resume_window()

        if open_session and saved and last_seen and utcnow() - last_seen <= window:
            self.session_id = int(open_session["id"])
            self.session_started_at = parse_iso(open_session["started_at"])
            self.live = {Platform(p): parse_iso(v["since"]) for p, v in saved.items()}
            self.unconfirmed = set(self.live)
            self._saved_heartbeats = {Platform(p): parse_iso(v["heartbeat_at"]) for p, v in saved.items()}
            log.info(
                "Resumed session %d; waiting up to %s for %s to confirm they're still live",
                self.session_id, window, ", ".join(p.value for p in self.unconfirmed),
            )
            self._tasks.append(asyncio.create_task(self._expire_unconfirmed(window), name="session-resume"))
        else:
            await self.db.clear_live_state()
            closed = await self.db.close_open_sessions(iso(last_seen) if last_seen else None)
            if closed:
                log.info("Closed %d session(s) left open by a previous run", closed)

        self._tasks.append(asyncio.create_task(self._heartbeat_loop(), name="session-heartbeat"))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        await self._touch()

    def snapshot(self) -> dict[str, Any]:
        return {
            "platforms": {p.value: p in self.live for p in TRACKED_PLATFORMS},
            "unconfirmed": sorted(p.value for p in self.unconfirmed),
            "session_id": self.session_id,
            "session_started_at": iso(self.session_started_at) if self.session_started_at else None,
        }

    # ----- bus processor ----------------------------------------------------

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

        if live and platform in self.live:
            # Already live: a connector confirming after a restart.
            if platform in self.unconfirmed:
                self.unconfirmed.discard(platform)
                log.info("%s confirmed live; session %s continues", platform, self.session_id)
                await self.bus.notify("live_state", self.snapshot())
            return self.session_id

        if live:
            self.live[platform] = event.ts
            if self.session_id is None:
                self.session_id = await self.db.create_session(iso(event.ts))
                self.session_started_at = event.ts
                log.info("Session %d started (%s went live)", self.session_id, platform)
            await self.db.set_platform_started(self.session_id, platform, iso(event.ts))
            await self.db.set_live(platform.value, iso(event.ts), iso(utcnow()))
            await self.bus.notify("live_state", self.snapshot())
            return self.session_id

        if platform in self.live:
            if platform in self.unconfirmed:
                # Never confirmed after a restart: it went offline while we were
                # down, so end it as of the previous run's last heartbeat.
                event.ts = min(event.ts, self._saved_heartbeats.get(platform, event.ts))
            del self.live[platform]
            self.unconfirmed.discard(platform)
            await self.db.remove_live(platform.value)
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

    # ----- background tasks -------------------------------------------------

    async def _touch(self) -> None:
        """Refresh the heartbeat of confirmed platforms. Unconfirmed ones keep the
        previous run's heartbeat so a second restart can't extend them."""
        confirmed = [p.value for p in self.live if p not in self.unconfirmed]
        await self.db.touch_live_state(iso(utcnow()), confirmed)

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            await self._touch()

    async def _expire_unconfirmed(self, window: timedelta) -> None:
        await asyncio.sleep(window.total_seconds())
        for platform in sorted(self.unconfirmed):
            ended_at = self._saved_heartbeats.get(platform, utcnow())
            log.info("%s didn't confirm it's still live; marking it offline as of %s", platform, iso(ended_at))
            await self.bus.publish(
                HubEvent(
                    ts=ended_at,
                    platform=platform,
                    kind=EventKind.STREAM_STATE,
                    payload={"live": False, "reason": "not_confirmed_after_restart"},
                )
            )
