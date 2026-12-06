"""Background upkeep: retention purge, automatic database backups and restores.

Restoring replaces the whole database (chat, events, transcripts, sessions and
settings), so it can't happen while the database is open. A restore request
only writes ``restore-pending.json`` in the data folder; the next start applies
it before the database opens (``apply_pending_restore``), after saving the
current database as ``backups/before-restore.db``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import Bootstrap
from .db import Database
from .models import iso, utcnow
from .settings import SettingsService

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 3600
BACKUP_INTERVALS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
BACKUP_GLOB = "stream-hub-*.db"
RESTORE_MARKER = "restore-pending.json"
BEFORE_RESTORE_NAME = "before-restore.db"


class RestoreError(Exception):
    pass


class Maintenance:
    def __init__(self, db: Database, settings: SettingsService, bootstrap: Bootstrap) -> None:
        self.db = db
        self.settings = settings
        self.bootstrap = bootstrap
        self._task: asyncio.Task[None] | None = None
        self.restored: dict[str, Any] | None = None  # what this start restored, for the settings page

    @property
    def backup_dir(self) -> Path:
        return self.bootstrap.backup_dir

    @property
    def restore_marker(self) -> Path:
        return self.bootstrap.data_dir / RESTORE_MARKER

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="maintenance")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise  # an error during cancellation must not swallow it
                log.exception("Maintenance run failed")
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

    async def run_once(self) -> None:
        await self.apply_retention()
        await self.maybe_auto_backup()

    async def apply_retention(self) -> dict[str, int] | None:
        days = self.settings.data.retention_days
        if not days:
            return None
        counts = await self.db.purge_before(iso(utcnow() - timedelta(days=days)))
        if any(counts.values()):
            log.info("Retention purge removed %s", counts)
        return counts

    async def maybe_auto_backup(self) -> Path | None:
        interval = BACKUP_INTERVALS.get(self.settings.data.auto_backup)
        if interval is None:
            return None
        last = self.last_backup_time()
        if last is not None and utcnow() - last < interval:
            return None
        return await self.backup_now()

    async def backup_now(self) -> Path:
        stamp = utcnow().strftime("%Y%m%d-%H%M%S")
        path = self.backup_dir / f"stream-hub-{stamp}.db"
        await self.db.backup_to(path)
        log.info("Database backed up to %s", path)
        self._prune()
        return path

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.backup_dir.exists():
            return []
        files = sorted(self.backup_dir.glob(BACKUP_GLOB), key=lambda p: p.stat().st_mtime, reverse=True)
        return [
            {
                "name": f.name,
                "size": f.stat().st_size,
                "created_at": iso(datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)),
            }
            for f in files
        ]

    def last_backup_time(self) -> datetime | None:
        backups = self.list_backups()
        if not backups:
            return None
        return datetime.fromisoformat(backups[0]["created_at"].replace("Z", "+00:00"))

    def _prune(self) -> None:
        keep = self.settings.data.backup_keep
        files = sorted(self.backup_dir.glob(BACKUP_GLOB), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            if self._pending_name() == old.name:
                continue  # don't delete the backup a restore is waiting for
            with contextlib.suppress(OSError):
                old.unlink()

    # ----- restore ----------------------------------------------------------

    def _backup_file(self, name: str) -> Path:
        """A backup by its listed name. Anything else (paths, other files) is refused."""
        if name not in {b["name"] for b in self.list_backups()}:
            raise RestoreError(f'There\'s no backup named "{name}"')
        return self.backup_dir / name

    def _pending_name(self) -> str | None:
        pending = self.pending_restore()
        return pending["name"] if pending else None

    def pending_restore(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.restore_marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and isinstance(data.get("name"), str) else None

    async def request_restore(self, name: str) -> dict[str, Any]:
        """Check the backup and schedule it for the next start."""
        path = self._backup_file(name)
        problem = await asyncio.to_thread(_check_database, path)
        if problem:
            raise RestoreError(f"{name} can't be restored: {problem}")
        marker = {"name": name, "requested_at": iso(utcnow())}
        self.restore_marker.parent.mkdir(parents=True, exist_ok=True)
        self.restore_marker.write_text(json.dumps(marker), encoding="utf-8")
        log.info("Restore of %s scheduled for the next start", name)
        return marker

    def cancel_restore(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.restore_marker.unlink()

    def apply_pending_restore(self, db_path: Path) -> dict[str, Any] | None:
        """Run before the database opens. Returns what was restored, if anything."""
        pending = self.pending_restore()
        if pending is None:
            if self.restore_marker.exists():  # unreadable marker
                self.cancel_restore()
            return None
        self.cancel_restore()  # one attempt only, so a bad backup can't stop every start
        source = self.backup_dir / Path(pending["name"]).name
        if not source.is_file():
            log.warning("Restore skipped: the backup %s is gone", source.name)
            self.restored = {"name": source.name, "ok": False, "detail": "The backup file was gone"}
            return self.restored
        problem = _check_database(source)
        if problem:
            log.warning("Restore skipped: %s is damaged (%s)", source.name, problem)
            self.restored = {"name": source.name, "ok": False, "detail": problem}
            return self.restored
        before = self.backup_dir / BEFORE_RESTORE_NAME
        if db_path.exists():
            before.unlink(missing_ok=True)
            with contextlib.closing(sqlite3.connect(db_path, timeout=30)) as conn:
                conn.execute("VACUUM INTO ?", (str(before),))
        for suffix in ("", "-wal", "-shm"):
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, db_path)
        log.info("Restored the database from %s (the previous one is in %s)", source.name, before.name)
        self.restored = {"name": source.name, "ok": True, "before": before.name if before.exists() else None,
                         "at": iso(utcnow())}
        return self.restored


def _check_database(path: Path) -> str | None:
    """None if `path` is a readable Stream Hub database, else what's wrong."""
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            result = conn.execute("PRAGMA quick_check").fetchone()
            if not result or result[0] != "ok":
                return "the file is damaged"
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return "it isn't a database file"
    if not {"sessions", "events", "settings"} <= tables:
        return "it isn't a Stream Hub database"
    return None
