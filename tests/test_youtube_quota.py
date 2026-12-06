from datetime import datetime, timezone
from pathlib import Path

import pytest

from stream_hub.bus import EventBus
from stream_hub.config import Bootstrap
from stream_hub.db import Database
from stream_hub.settings import SettingsService
from stream_hub.youtube.quota import QuotaTracker, next_reset, pacific_offset, quota_day


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("moment", "hours"),
    [
        (utc(2026, 1, 15, 12), -8),
        (utc(2026, 7, 1, 12), -7),
        (utc(2026, 3, 8, 9, 59), -8),  # 2026-03-08 is the second Sunday of March
        (utc(2026, 3, 8, 10, 0), -7),
        (utc(2026, 11, 1, 8, 59), -7),  # 2026-11-01 is the first Sunday of November
        (utc(2026, 11, 1, 9, 0), -8),
    ],
)
def test_pacific_offset(moment: datetime, hours: int):
    assert pacific_offset(moment).total_seconds() == hours * 3600


def test_quota_day_and_reset():
    # 07:30 UTC on Dec 6 is still Dec 5 in California.
    assert quota_day(utc(2026, 12, 6, 7, 30)) == "2026-12-05"
    assert quota_day(utc(2026, 12, 6, 8, 0)) == "2026-12-06"
    assert next_reset(utc(2026, 12, 6, 7, 30)) == utc(2026, 12, 6, 8)
    assert next_reset(utc(2026, 7, 1, 12)) == utc(2026, 7, 2, 7)


@pytest.fixture
async def tracker(tmp_path: Path):
    bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
    db = Database(tmp_path / "hub.db")
    await db.open()
    bus = EventBus()
    settings = SettingsService(db, bus, bootstrap)
    await settings.load()
    await settings.update("platforms", {"youtube_quota_budget": 100, "youtube_quota_warn_percent": 50})
    notices: list[dict] = []

    async def on_quota(data: dict) -> None:
        notices.append(data)

    bus.on_notice("youtube.quota", on_quota)
    t = QuotaTracker(db, settings, bus)
    t.notices = notices  # type: ignore[attr-defined]
    yield t
    await db.close()


async def test_spending_is_stored_per_day(tracker: QuotaTracker):
    assert await tracker.state() == "ok"
    await tracker.spend(30)
    await tracker.spend(25)
    assert await tracker.used() == 55
    assert await tracker.db.get_quota(quota_day(), "youtube") == 55
    assert await tracker.state() == "warn"
    assert await tracker.can_spend(45) and not await tracker.can_spend(46)
    await tracker.spend(45)
    assert await tracker.state() == "exhausted"
    assert tracker.notices[-1]["state"] == "exhausted" and tracker.notices[-1]["used"] == 100  # type: ignore[attr-defined]


async def test_google_quota_exceeded_pauses_for_the_day(tracker: QuotaTracker):
    await tracker.spend(1)
    await tracker.mark_exhausted()
    assert await tracker.state() == "exhausted"
    assert not await tracker.can_spend(1)
    assert await tracker.used() == 1  # nothing invented in the usage record
