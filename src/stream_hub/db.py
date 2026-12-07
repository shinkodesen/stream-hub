"""SQLite storage for sessions, chat, events, transcript segments and settings."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from pathlib import Path
from typing import Any

import aiosqlite

from .models import STORED_EVENT_KINDS, EventKind, HubEvent, Platform, iso, utcnow

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS sessions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at         TEXT NOT NULL,
    ended_at           TEXT,
    twitch_started_at  TEXT,
    youtube_started_at TEXT
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id           TEXT PRIMARY KEY,
    session_id   INTEGER,
    ts           TEXT NOT NULL,
    platform     TEXT NOT NULL,
    user_id      TEXT,
    user_name    TEXT,
    text         TEXT,
    is_bot       INTEGER NOT NULL DEFAULT 0,
    user_json    TEXT,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_session_ts ON chat_messages(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_chat_ts ON chat_messages(ts);

CREATE TABLE IF NOT EXISTS events (
    id           TEXT PRIMARY KEY,
    session_id   INTEGER,
    ts           TEXT NOT NULL,
    platform     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    user_id      TEXT,
    user_name    TEXT,
    user_json    TEXT,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session_ts ON events(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS transcript_segments (
    id             TEXT PRIMARY KEY,
    session_id     INTEGER,
    start_ts       TEXT NOT NULL,
    end_ts         TEXT,
    text           TEXT NOT NULL,
    words_json     TEXT,
    avg_logprob    REAL,
    no_speech_prob REAL,
    hidden         INTEGER NOT NULL DEFAULT 0,
    payload_json   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transcript_session_ts ON transcript_segments(session_id, start_ts);
CREATE INDEX IF NOT EXISTS idx_transcript_ts ON transcript_segments(start_ts);

CREATE TABLE IF NOT EXISTS settings (
    section    TEXT PRIMARY KEY,
    json       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quota_usage (
    date     TEXT NOT NULL,
    platform TEXT NOT NULL,
    units    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (date, platform)
);
"""

# v2: persisted live state so a restart mid-stream can resume the session.
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS live_state (
    platform     TEXT PRIMARY KEY,
    since        TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL
);
"""

FEED_QUERY = """
SELECT * FROM (
    SELECT id, session_id, ts, platform, 'chat' AS kind, user_json, payload_json
      FROM chat_messages
    UNION ALL
    SELECT id, session_id, ts, platform, kind, user_json, payload_json
      FROM events
    UNION ALL
    SELECT id, session_id, start_ts AS ts, 'hub' AS platform, 'transcript' AS kind,
           NULL AS user_json, payload_json
      FROM transcript_segments
)
WHERE (:session_id IS NULL OR session_id = :session_id)
ORDER BY ts DESC
LIMIT :limit
"""

TIMELINE_QUERY = """
SELECT * FROM (
    SELECT id, ts, platform, 'chat' AS kind, user_json, payload_json
      FROM chat_messages WHERE session_id = :session_id
    UNION ALL
    SELECT id, ts, platform, kind, user_json, payload_json
      FROM events WHERE session_id = :session_id
    UNION ALL
    SELECT id, start_ts AS ts, 'hub' AS platform, 'transcript' AS kind, NULL AS user_json, payload_json
      FROM transcript_segments WHERE session_id = :session_id
)
ORDER BY ts, id
"""

_SESSION_START_COLUMNS = {
    Platform.TWITCH: "twitch_started_at",
    Platform.YOUTUBE: "youtube_started_at",
    Platform.YOUTUBE_VERTICAL: "youtube_started_at",
}


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._backup_lock = asyncio.Lock()  # backups share a temporary file name

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not open")
        return self._conn

    async def open(self) -> None:
        if str(self.path) != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._migrate()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def _migrate(self) -> None:
        async with self.conn.execute("PRAGMA user_version") as cur:
            row = await cur.fetchone()
        version = row[0] if row else 0
        if version >= SCHEMA_VERSION:
            return
        if version < 1:
            await self.conn.executescript(SCHEMA_V1)
        if version < 2:
            await self.conn.executescript(SCHEMA_V2)
        await self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        await self.conn.commit()
        log.info("Database schema migrated from v%d to v%d", version, SCHEMA_VERSION)

    # ----- events -----------------------------------------------------------

    async def store_event(self, event: HubEvent) -> bool:
        """Persist an event in the right table. Returns True if a row was inserted."""
        user_json = event.user.model_dump_json() if event.user else None
        user_id = event.user.id if event.user else None
        user_name = event.user.display_name if event.user else None
        payload_json = json.dumps(event.payload)
        ts = iso(event.ts)

        if event.kind == EventKind.CHAT:
            sql = (
                "INSERT OR IGNORE INTO chat_messages (id, session_id, ts, platform, user_id, user_name, "
                "text, is_bot, user_json, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?)"
            )
            params: tuple[Any, ...] = (
                event.id, event.session_id, ts, event.platform.value, user_id, user_name,
                str(event.payload.get("text", "")), int(bool(event.user and event.user.is_bot)),
                user_json, payload_json,
            )
        elif event.kind == EventKind.TRANSCRIPT:
            p = event.payload
            sql = (
                "INSERT OR IGNORE INTO transcript_segments (id, session_id, start_ts, end_ts, text, "
                "words_json, avg_logprob, no_speech_prob, hidden, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?)"
            )
            params = (
                event.id, event.session_id, ts, p.get("end_ts"), str(p.get("text", "")),
                json.dumps(p.get("words")) if p.get("words") is not None else None,
                p.get("avg_logprob"), p.get("no_speech_prob"), int(bool(p.get("hidden"))),
                payload_json,
            )
        elif event.kind in STORED_EVENT_KINDS:
            sql = (
                "INSERT OR IGNORE INTO events (id, session_id, ts, platform, kind, user_id, user_name, "
                "user_json, payload_json) VALUES (?,?,?,?,?,?,?,?,?)"
            )
            params = (
                event.id, event.session_id, ts, event.platform.value, event.kind.value,
                user_id, user_name, user_json, payload_json,
            )
        else:
            return False

        cur = await self.conn.execute(sql, params)
        await self.conn.commit()
        return cur.rowcount == 1

    async def feed(self, limit: int = 200, session_id: int | None = None) -> list[dict[str, Any]]:
        """Merged chat + events + transcript, oldest first.

        Includes low-confidence voice (payload ``hidden: true``); the dashboard
        hides it unless asked to show it.
        """
        async with self.conn.execute(FEED_QUERY, {"session_id": session_id, "limit": limit}) as cur:
            rows = await cur.fetchall()
        items = [
            {
                "id": r["id"],
                "session_id": r["session_id"],
                "ts": r["ts"],
                "platform": r["platform"],
                "kind": r["kind"],
                "user": json.loads(r["user_json"]) if r["user_json"] else None,
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]
        items.reverse()
        return items

    async def timeline(self, session_id: int) -> list[dict[str, Any]]:
        """Everything in a session (chat, events, all voice), oldest first."""
        async with self.conn.execute(TIMELINE_QUERY, {"session_id": session_id}) as cur:
            rows = await cur.fetchall()
        return [
            {
                "id": r["id"],
                "session_id": session_id,
                "ts": r["ts"],
                "platform": r["platform"],
                "kind": r["kind"],
                "user": json.loads(r["user_json"]) if r["user_json"] else None,
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]
    async def latest_event(self, kinds: list[str]) -> dict[str, Any] | None:
        """The most recent stored event of any of these kinds (used to restore Touch Portal states)."""
        if not kinds:
            return None
        marks = ",".join("?" * len(kinds))
        async with self.conn.execute(
            f"SELECT ts, platform, kind, user_name, payload_json FROM events WHERE kind IN ({marks}) "
            "ORDER BY ts DESC LIMIT 1",
            kinds,
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return {**{k: row[k] for k in ("ts", "platform", "kind", "user_name")}, "payload": json.loads(row["payload_json"])}

    async def session_event_totals(self, session_id: int) -> dict[str, dict[str, int]]:
        """Per kind: how many events, and the sum of their `count` (gift bombs) for a session."""
        async with self.conn.execute(
            "SELECT kind, COUNT(*) AS n, COALESCE(SUM(CAST(json_extract(payload_json, '$.count') AS INTEGER)), 0) AS total "
            "FROM events WHERE session_id = ? GROUP BY kind",
            (session_id,),
        ) as cur:
            return {r["kind"]: {"events": r["n"], "count": r["total"]} for r in await cur.fetchall()}

    # ----- sessions ---------------------------------------------------------

    async def create_session(self, started_at: str) -> int:
        cur = await self.conn.execute("INSERT INTO sessions (started_at) VALUES (?)", (started_at,))
        await self.conn.commit()
        assert cur.lastrowid is not None
        return cur.lastrowid

    async def end_session(self, session_id: int, ended_at: str) -> None:
        await self.conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (ended_at, session_id))
        await self.conn.commit()

    async def set_platform_started(self, session_id: int, platform: Platform, ts: str) -> None:
        column = _SESSION_START_COLUMNS.get(platform)
        if column is None:
            return
        await self.conn.execute(
            f"UPDATE sessions SET {column} = COALESCE({column}, ?) WHERE id = ?", (ts, session_id)
        )
        await self.conn.commit()

    async def close_open_sessions(self, last_seen: str | None = None) -> int:
        """End sessions left open by a previous run.

        The end time is the later of the session's last activity and
        `last_seen` (the previous run's last heartbeat), if given.
        """
        cur = await self.conn.execute(
            """
            UPDATE sessions SET ended_at = MAX(
                COALESCE((SELECT MAX(ts) FROM (
                    SELECT ts FROM chat_messages WHERE session_id = sessions.id
                    UNION ALL SELECT ts FROM events WHERE session_id = sessions.id
                    UNION ALL SELECT start_ts FROM transcript_segments WHERE session_id = sessions.id
                )), started_at),
                COALESCE(:last_seen, started_at))
            WHERE ended_at IS NULL
            """,
            {"last_seen": last_seen},
        )
        await self.conn.commit()
        return cur.rowcount

    async def get_open_session(self) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT * FROM sessions WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def get_session(self, session_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def transcript_segments(self, session_id: int) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT id, start_ts, end_ts, text FROM transcript_segments "
            "WHERE session_id = ? AND hidden = 0 ORDER BY start_ts",
            (session_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ----- live state -------------------------------------------------------

    async def load_live_state(self) -> dict[str, dict[str, str]]:
        async with self.conn.execute("SELECT platform, since, heartbeat_at FROM live_state") as cur:
            rows = await cur.fetchall()
        return {r["platform"]: {"since": r["since"], "heartbeat_at": r["heartbeat_at"]} for r in rows}

    async def set_live(self, platform: str, since: str, heartbeat_at: str) -> None:
        await self.conn.execute(
            "INSERT INTO live_state (platform, since, heartbeat_at) VALUES (?,?,?) "
            "ON CONFLICT(platform) DO UPDATE SET heartbeat_at = excluded.heartbeat_at",
            (platform, since, heartbeat_at),
        )
        await self.conn.commit()

    async def remove_live(self, platform: str) -> None:
        await self.conn.execute("DELETE FROM live_state WHERE platform = ?", (platform,))
        await self.conn.commit()

    async def clear_live_state(self) -> None:
        await self.conn.execute("DELETE FROM live_state")
        await self.conn.commit()

    async def touch_live_state(self, heartbeat_at: str, platforms: list[str]) -> None:
        if not platforms:
            return
        marks = ",".join("?" * len(platforms))
        await self.conn.execute(
            f"UPDATE live_state SET heartbeat_at = ? WHERE platform IN ({marks})", (heartbeat_at, *platforms)
        )
        await self.conn.commit()

    # ----- API quota -------------------------------------------------------

    async def add_quota(self, date: str, platform: str, units: int) -> int:
        """Add units to a day's usage and return the new total."""
        await self.conn.execute(
            "INSERT INTO quota_usage (date, platform, units) VALUES (?,?,?) "
            "ON CONFLICT(date, platform) DO UPDATE SET units = units + excluded.units",
            (date, platform, units),
        )
        await self.conn.commit()
        return await self.get_quota(date, platform)

    async def get_quota(self, date: str, platform: str) -> int:
        async with self.conn.execute(
            "SELECT units FROM quota_usage WHERE date = ? AND platform = ?", (date, platform)
        ) as cur:
            row = await cur.fetchone()
        return int(row["units"]) if row else 0

    async def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        async with self.conn.execute(
            """
            SELECT s.*,
                (SELECT COUNT(*) FROM chat_messages WHERE session_id = s.id) AS chat_count,
                (SELECT COUNT(*) FROM events WHERE session_id = s.id AND kind != 'stream_state') AS event_count,
                (SELECT COUNT(*) FROM transcript_segments WHERE session_id = s.id) AS transcript_count
            FROM sessions s ORDER BY s.id DESC LIMIT ?
            """,
            (limit,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ----- settings ---------------------------------------------------------

    async def get_setting(self, section: str) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT json FROM settings WHERE section = ?", (section,)) as cur:
            row = await cur.fetchone()
        return json.loads(row["json"]) if row else None

    async def put_setting(self, section: str, data: dict[str, Any]) -> None:
        await self.conn.execute(
            "INSERT INTO settings (section, json, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(section) DO UPDATE SET json = excluded.json, updated_at = excluded.updated_at",
            (section, json.dumps(data), iso(utcnow())),
        )
        await self.conn.commit()

    # ----- maintenance ------------------------------------------------------

    async def purge_before(self, cutoff: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table, column in (
            ("chat_messages", "ts"),
            ("events", "ts"),
            ("transcript_segments", "start_ts"),
        ):
            cur = await self.conn.execute(f"DELETE FROM {table} WHERE {column} < ?", (cutoff,))
            counts[table] = cur.rowcount
        cur = await self.conn.execute(
            "DELETE FROM sessions WHERE ended_at IS NOT NULL AND ended_at < ?", (cutoff,)
        )
        counts["sessions"] = cur.rowcount
        await self.conn.commit()
        return counts

    async def backup_to(self, target: Path) -> None:
        """Write a consistent copy of the database to `target`.

        Uses VACUUM INTO rather than SQLite's backup API: Python's backup()
        retries forever while either file is busy (a new file being scanned
        by antivirus is enough), which stalled the whole database. VACUUM INTO
        honours the busy timeout and fails cleanly.

        It runs on a separate, short-lived connection. Every write here is an
        execute followed by an awaited commit, so on the main connection a
        backup could land between the two and fail with "cannot VACUUM from
        within a transaction". A second connection sees only committed data
        (WAL lets it read while the main connection writes).

        It writes to a temporary name first, so a failed backup never leaves a
        partial file that looks like a real one. Cancelling (e.g. shutting
        down) can't stop the copy on the database thread, so a backup that
        has started finishes, and the cancellation is passed on afterwards.
        """
        task = asyncio.ensure_future(self._vacuum_into(target))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await task
            raise

    async def _vacuum_into(self, target: Path) -> None:
        async with self._backup_lock:
            await self._vacuum_into_locked(target)

    async def _vacuum_into_locked(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".partial")
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        try:
            if str(self.path) == ":memory:":
                await self.conn.commit()  # no other connection can see it
                await self.conn.execute("VACUUM INTO ?", (str(tmp),))
            else:
                async with aiosqlite.connect(self.path, timeout=30) as conn:
                    await conn.execute("VACUUM INTO ?", (str(tmp),))
            tmp.replace(target)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)


def read_setting_sync(db_path: Path, section: str) -> dict[str, Any] | None:
    """Read one settings section before the async app starts (used for the bind address)."""
    import sqlite3

    if not db_path.exists():
        return None
    try:
        with sqlite3.connect(db_path) as conn:
            row = conn.execute("SELECT json FROM settings WHERE section = ?", (section,)).fetchone()
    except sqlite3.Error:
        return None
    return json.loads(row[0]) if row else None
