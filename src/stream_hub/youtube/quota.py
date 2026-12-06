"""YouTube Data API quota tracking.

Google gives each Cloud project a daily allowance (10,000 units by default)
that resets at midnight Pacific time. Every request costs units, even a
rejected one. Stream Hub counts what it spends per Pacific day in the
``quota_usage`` table, warns past a threshold and stops calling YouTube once
the budget set in Settings, Platforms is used up.

Costs come from Google's quota table (developers.google.com/youtube/v3/determine_quota_cost).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from ..bus import EventBus
from ..db import Database
from ..models import iso, utcnow
from ..settings import SettingsService

log = logging.getLogger(__name__)

PLATFORM = "youtube"

# Units per call.
COSTS: dict[str, int] = {
    "liveBroadcasts.list": 1,
    "liveStreams.list": 1,
    "liveChatMessages.list": 5,
    "channels.list": 1,
}

QuotaState = Literal["ok", "warn", "exhausted"]


def _nth_sunday(year: int, month: int, n: int) -> int:
    first = datetime(year, month, 1).weekday()  # Monday = 0
    return 1 + (6 - first) % 7 + 7 * (n - 1)


def pacific_offset(now: datetime) -> timedelta:
    """UTC offset of US Pacific time (PST/PDT) at ``now``, without needing tz data.

    Daylight time runs from 2:00 on the second Sunday of March to 2:00 on the
    first Sunday of November (US rules since 2007).
    """
    now = now.astimezone(timezone.utc)
    y = now.year
    dst_start = datetime(y, 3, _nth_sunday(y, 3, 2), 10, tzinfo=timezone.utc)  # 02:00 PST
    dst_end = datetime(y, 11, _nth_sunday(y, 11, 1), 9, tzinfo=timezone.utc)  # 02:00 PDT
    return timedelta(hours=-7) if dst_start <= now < dst_end else timedelta(hours=-8)


def quota_day(now: datetime | None = None) -> str:
    """The Pacific date YouTube counts quota against, like 2026-12-06."""
    now = now or utcnow()
    return (now.astimezone(timezone.utc) + pacific_offset(now)).date().isoformat()


def next_reset(now: datetime | None = None) -> datetime:
    """When the quota next resets (midnight Pacific), in UTC."""
    now = (now or utcnow()).astimezone(timezone.utc)
    local = now + pacific_offset(now)
    midnight_local = datetime(local.year, local.month, local.day, tzinfo=timezone.utc) + timedelta(days=1)
    # Convert back using the offset in force at that moment (an hour off at most on DST days).
    guess = midnight_local - pacific_offset(now)
    return midnight_local - pacific_offset(guess)


class QuotaTracker:
    def __init__(self, db: Database, settings: SettingsService, bus: EventBus) -> None:
        self.db = db
        self.settings = settings
        self.bus = bus
        self._day = ""
        self._used = 0
        self._last_state: QuotaState | None = None
        self._google_exhausted_day = ""  # Google reported quotaExceeded on this day

    @property
    def budget(self) -> int:
        return self.settings.platforms.youtube_quota_budget

    @property
    def warn_at(self) -> int:
        return self.budget * self.settings.platforms.youtube_quota_warn_percent // 100

    async def used(self) -> int:
        day = quota_day()
        if day != self._day:
            self._day = day
            self._used = await self.db.get_quota(day, PLATFORM)
        return self._used

    async def state(self) -> QuotaState:
        used = await self.used()
        if used >= self.budget or self._google_exhausted_day == self._day:
            return "exhausted"
        if used >= self.warn_at:
            return "warn"
        return "ok"

    async def can_spend(self, units: int = 1) -> bool:
        used = await self.used()
        return used + units <= self.budget and self._google_exhausted_day != self._day

    async def spend(self, units: int) -> None:
        day = quota_day()
        self._day = day
        self._used = await self.db.add_quota(day, PLATFORM, units)
        state = await self.state()
        if state != self._last_state:
            if state == "warn":
                log.warning("YouTube quota: %d of %d units used today", self._used, self.budget)
            elif state == "exhausted":
                log.warning("YouTube quota budget used up (%d units); pausing until midnight Pacific", self._used)
            self._last_state = state
        await self.bus.notify("youtube.quota", await self.snapshot())

    async def mark_exhausted(self) -> None:
        """Google says the project is out of quota (the project may be shared, or
        its limit lower than the budget): stop until the next Pacific day."""
        await self.used()
        self._google_exhausted_day = self._day
        log.warning("Google reports the YouTube quota is used up; pausing until midnight Pacific")
        await self.bus.notify("youtube.quota", await self.snapshot())

    async def snapshot(self) -> dict[str, Any]:
        used = await self.used()
        return {
            "day": self._day,
            "used": used,
            "budget": self.budget,
            "warn_at": self.warn_at,
            "state": await self.state(),
            "resets_at": iso(next_reset()),
        }
