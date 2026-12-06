"""Session resume across restarts."""

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from stream_hub.bus import EventBus
from stream_hub.db import Database
from stream_hub.models import EventKind, HubEvent, Platform, User, iso, utcnow
from stream_hub.sessions import SessionManager


class Run:
    """One app run: a database connection, bus and session manager."""

    def __init__(self, path: Path, window: timedelta = timedelta(minutes=15)) -> None:
        self.db = Database(path)
        self.bus = EventBus()
        self.sessions = SessionManager(self.db, self.bus, resume_window=lambda: window, heartbeat_seconds=3600)

    async def __aenter__(self) -> "Run":
        await self.db.open()
        await self.sessions.start()
        self.bus.add_processor(self.sessions.process)
        self.bus.on_event(self.db.store_event)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.sessions.stop()
        await self.db.close()

    async def state(self, platform: Platform, live: bool) -> HubEvent:
        e = HubEvent(platform=platform, kind=EventKind.STREAM_STATE, payload={"live": live})
        await self.bus.publish(e)
        return e

    async def chat(self) -> HubEvent:
        e = HubEvent(
            platform=Platform.TWITCH, kind=EventKind.CHAT, payload={"text": "hi"},
            user=User(id="a", login="a", display_name="a", platform=Platform.TWITCH),
        )
        await self.bus.publish(e)
        return e


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "hub.db"


async def test_restart_resumes_session_and_confirms(db_path: Path):
    async with Run(db_path) as run:
        await run.state(Platform.TWITCH, True)
        await run.state(Platform.YOUTUBE, True)
        sid = run.sessions.session_id

    async with Run(db_path) as run:
        assert run.sessions.session_id == sid
        assert run.sessions.snapshot()["unconfirmed"] == ["twitch", "youtube"]
        assert (await run.chat()).session_id == sid

        await run.state(Platform.TWITCH, True)  # connector confirms
        assert run.sessions.snapshot()["unconfirmed"] == ["youtube"]
        await run.state(Platform.YOUTUBE, False)
        await run.state(Platform.TWITCH, False)
        assert run.sessions.session_id is None

    async with Run(db_path) as run:
        rows = await run.db.list_sessions()
        assert len(rows) == 1 and rows[0]["ended_at"] is not None
        assert run.sessions.session_id is None


async def test_unconfirmed_platforms_go_offline_at_last_heartbeat(db_path: Path):
    async with Run(db_path) as run:
        await run.state(Platform.TWITCH, True)
        sid = run.sessions.session_id
    heartbeat = (await _live_rows(db_path))["twitch"]["heartbeat_at"]

    async with Run(db_path, window=timedelta(seconds=0.2)) as run:
        assert run.sessions.session_id == sid
        # Wait for the window to expire; a fixed sleep was too short on slow CI runners.
        async with asyncio.timeout(5):
            while run.sessions.session_id is not None:
                await asyncio.sleep(0.05)
        rows = await run.db.list_sessions()
        assert rows[0]["ended_at"] == heartbeat
        feed = await run.db.feed()
        assert feed[-1]["payload"] == {"live": False, "reason": "not_confirmed_after_restart"}


async def test_no_resume_when_down_longer_than_window(db_path: Path):
    async with Run(db_path) as run:
        went_live = await run.state(Platform.TWITCH, True)

    # Pretend the last heartbeat was an hour ago.
    old = iso(utcnow() - timedelta(hours=1))
    db = Database(db_path)
    await db.open()
    await db.conn.execute("UPDATE live_state SET heartbeat_at = ?", (old,))
    await db.conn.commit()
    await db.close()

    async with Run(db_path) as run:
        assert run.sessions.session_id is None and run.sessions.live == {}
        rows = await run.db.list_sessions()
        # Ends at the later of last activity and last heartbeat; here the go-live event.
        assert rows[0]["ended_at"] == iso(went_live.ts)
        assert await run.db.load_live_state() == {}


async def test_unconfirmed_heartbeat_not_refreshed(db_path: Path):
    async with Run(db_path) as run:
        await run.state(Platform.TWITCH, True)
    before = (await _live_rows(db_path))["twitch"]["heartbeat_at"]

    async with Run(db_path) as run:
        await asyncio.sleep(0.01)
        await run.sessions.stop()  # stop touches only confirmed platforms
    assert (await _live_rows(db_path))["twitch"]["heartbeat_at"] == before


async def test_migrates_v1_database(db_path: Path):
    import sqlite3

    from stream_hub.db import SCHEMA_V1

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_V1)
        conn.execute("PRAGMA user_version = 1")
    async with Run(db_path) as run:
        assert await run.db.load_live_state() == {}


async def _live_rows(path: Path) -> dict[str, dict[str, str]]:
    db = Database(path)
    await db.open()
    try:
        return await db.load_live_state()
    finally:
        await db.close()


async def test_offline_while_unconfirmed_ends_at_last_heartbeat(db_path: Path):
    async with Run(db_path) as run:
        await run.state(Platform.TWITCH, True)
        sid = run.sessions.session_id
    heartbeat = (await _live_rows(db_path))["twitch"]["heartbeat_at"]

    async with Run(db_path) as run:
        await asyncio.sleep(0.01)
        # The Twitch connector reconnects and finds the channel offline.
        await run.state(Platform.TWITCH, False)
        assert run.sessions.session_id is None
        rows = await run.db.list_sessions()
        assert rows[0]["id"] == sid and rows[0]["ended_at"] == heartbeat
