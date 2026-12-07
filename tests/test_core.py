import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from stream_hub.bus import EventBus
from stream_hub.config import Bootstrap, load_bootstrap, save_bootstrap
from stream_hub.db import Database
from stream_hub.models import EventKind, HubEvent, Platform, User, iso, utcnow
from stream_hub.sessions import SessionManager


def user(name: str, platform: Platform = Platform.TWITCH) -> User:
    return User(id=name, login=name, display_name=name, platform=platform)


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.open()
    yield database
    await database.close()


def test_iso_is_utc_millis():
    ts = utcnow()
    s = iso(ts)
    assert s.endswith("Z") and len(s) == len("2026-12-05T19:02:11.123Z")


def test_bootstrap_roundtrip(tmp_path: Path):
    path = tmp_path / "stream-hub.toml"
    b = load_bootstrap(path)  # creates defaults
    assert path.exists() and b.port == 3000
    b.port = 3100
    b.data_dir = tmp_path / r"data\with\backslashes"
    save_bootstrap(b)
    again = load_bootstrap(path)
    assert again.port == 3100 and again.data_dir == b.data_dir


async def test_bus_dedupes_and_broadcasts():
    bus = EventBus()
    seen: list[str] = []

    async def handler(e: HubEvent) -> None:
        seen.append(e.id)

    bus.on_event(handler)
    event = HubEvent(platform=Platform.TWITCH, kind=EventKind.FOLLOW, user=user("a"))
    with bus.subscribe() as q:
        assert await bus.publish(event) is True
        assert await bus.publish(event) is False
        msg = q.get_nowait()
        assert msg["type"] == "event" and msg["data"]["id"] == event.id
        assert q.empty()
    assert seen == [event.id]


async def test_feed_merges_tables_in_time_order(db: Database):
    t0 = utcnow()
    events = [
        HubEvent(ts=t0, platform=Platform.TWITCH, kind=EventKind.CHAT, user=user("a"), payload={"text": "hi"}),
        HubEvent(ts=t0 + timedelta(seconds=3), platform=Platform.TWITCH, kind=EventKind.FOLLOW, user=user("b")),
        # Transcript captured before the follow but stored after it.
        HubEvent(ts=t0 + timedelta(seconds=1), platform=Platform.HUB, kind=EventKind.TRANSCRIPT,
                 payload={"text": "hello chat"}),
        HubEvent(ts=t0 + timedelta(seconds=4), platform=Platform.HUB, kind=EventKind.SYSTEM, payload={}),
    ]
    stored = [await db.store_event(e) for e in events]
    assert stored == [True, True, True, False]  # system notices are not persisted
    assert await db.store_event(events[0]) is False  # duplicate id

    feed = await db.feed()
    assert [f["kind"] for f in feed] == ["chat", "transcript", "follow"]
    assert feed[0]["payload"]["text"] == "hi" and feed[0]["user"]["login"] == "a"


async def test_sessions_follow_platform_live_state(db: Database):
    bus = EventBus()
    sessions = SessionManager(db, bus)
    await sessions.start()
    bus.add_processor(sessions.process)
    bus.on_event(db.store_event)

    def state(platform: Platform, live: bool) -> HubEvent:
        return HubEvent(platform=platform, kind=EventKind.STREAM_STATE, payload={"live": live})

    chat = HubEvent(platform=Platform.TWITCH, kind=EventKind.CHAT, user=user("a"), payload={"text": "x"})
    await bus.publish(chat)
    assert chat.session_id is None

    await bus.publish(state(Platform.TWITCH, True))
    sid = sessions.session_id
    assert sid is not None
    await bus.publish(state(Platform.YOUTUBE, True))
    assert sessions.session_id == sid

    await bus.publish(state(Platform.TWITCH, False))
    assert sessions.session_id == sid  # YouTube still live

    offline = state(Platform.YOUTUBE, False)
    await bus.publish(offline)
    assert sessions.session_id is None and offline.session_id == sid

    rows = await db.list_sessions()
    assert rows[0]["id"] == sid
    assert rows[0]["ended_at"] is not None
    assert rows[0]["twitch_started_at"] and rows[0]["youtube_started_at"]


async def test_close_open_sessions_on_restart(db: Database):
    sid = await db.create_session(iso(utcnow()))
    assert await db.close_open_sessions() == 1
    rows = await db.list_sessions()
    assert rows[0]["id"] == sid and rows[0]["ended_at"] is not None


async def test_purge_before(db: Database):
    old = HubEvent(ts=utcnow() - timedelta(days=40), platform=Platform.TWITCH, kind=EventKind.CHAT,
                   user=user("a"), payload={"text": "old"})
    new = HubEvent(platform=Platform.TWITCH, kind=EventKind.CHAT, user=user("a"), payload={"text": "new"})
    await db.store_event(old)
    await db.store_event(new)
    counts = await db.purge_before(iso(utcnow() - timedelta(days=30)))
    assert counts["chat_messages"] == 1
    assert [f["payload"]["text"] for f in await db.feed()] == ["new"]


def test_bootstrap_paths():
    b = Bootstrap(data_dir=Path("X:/data"))
    assert b.db_path.name == "stream-hub.db" and b.log_dir.name == "logs"


async def test_backup_is_a_readable_copy(tmp_path):
    import sqlite3

    database = Database(tmp_path / "hub.db")
    await database.open()
    await database.put_setting("server", {"port": 3001})
    await database.backup_to(tmp_path / "backups" / "copy.db")
    with sqlite3.connect(tmp_path / "backups" / "copy.db") as copy:
        assert copy.execute("SELECT json FROM settings WHERE section = 'server'").fetchone()[0] == '{"port": 3001}'
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == ["copy.db"]
    await database.close()


async def test_backup_during_an_open_write(tmp_path):
    # A write that has executed but not yet committed must not break the backup.
    import sqlite3

    database = Database(tmp_path / "hub.db")
    await database.open()
    try:
        await database.put_setting("server", {"port": 3001})
        await database.conn.execute("INSERT INTO settings VALUES ('pending', '{}', '2026-01-01')")
        assert database.conn.in_transaction
        await database.backup_to(tmp_path / "copy.db")
        with sqlite3.connect(tmp_path / "copy.db") as copy:
            sections = {r[0] for r in copy.execute("SELECT section FROM settings")}
        assert "server" in sections and "pending" not in sections  # only committed data
        assert database.conn.in_transaction  # the write is untouched
        await database.conn.commit()
    finally:
        await database.close()


async def test_cancelled_backup_finishes_first(tmp_path):
    database = Database(tmp_path / "hub.db")
    await database.open()
    task = asyncio.create_task(database.backup_to(tmp_path / "backup.db"))
    await asyncio.sleep(0.01)  # let the copy start on the database thread
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (tmp_path / "backup.db").stat().st_size > 0
    assert not (tmp_path / "backup.db.partial").exists()
    await database.put_setting("data", {"backup_keep": 3})  # the connection still works
    await database.close()


async def test_maintenance_stops_during_backup(tmp_path):
    from stream_hub.bus import EventBus
    from stream_hub.maintenance import Maintenance
    from stream_hub.settings import SettingsService

    bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
    database = Database(tmp_path / "hub.db")
    await database.open()
    settings = SettingsService(database, EventBus(), bootstrap)
    await settings.load()
    maintenance = Maintenance(database, settings, bootstrap)
    await maintenance.start()  # the first weekly backup starts right away
    await asyncio.sleep(0.01)
    async with asyncio.timeout(5):
        await maintenance.stop()
    await database.close()
