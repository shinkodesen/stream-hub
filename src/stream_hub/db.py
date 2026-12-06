"""SQLite storage for sessions, chat, events, transcript segments and settings."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import aiosqlite

from .models import STORED_EVENT_KINDS, EventKind, HubEvent, Platform, iso, utcnow

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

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
      FROM transcript_segments WHERE hidden = 0
)
WHERE (:session_id IS NULL OR session_id = :session_id)
ORDER BY ts DESC
LIMIT :limit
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
        if version < 1:
            await self.conn.executescript(SCHEMA_V1)
            await self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            await self.conn.commit()
            log.info("Database schema created (v%d)", SCHEMA_VERSION)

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
        """Merged chat + events + transcript, oldest first."""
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

    async def close_open_sessions(self) -> int:
        """End sessions left open by a previous run (crash or restart)."""
        cur = await self.conn.execute(
            """
            UPDATE sessions SET ended_at = COALESCE(
                (SELECT MAX(ts) FROM (
                    SELECT ts FROM chat_messages WHERE session_id = sessions.id
                    UNION ALL SELECT ts FROM events WHERE session_id = sessions.id
                    UNION ALL SELECT start_ts FROM transcript_segments WHERE session_id = sessions.id
                )),
                started_at)
            WHERE ended_at IS NULL
            """
        )
        await self.conn.commit()
        return cur.rowcount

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
        target.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(target) as dst:
            await self.conn.backup(dst)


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
