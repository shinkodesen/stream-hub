"""Background upkeep: retention purge and automatic database backups."""

from __future__ import annotations

import asyncio
import contextlib
import logging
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


class Maintenance:
    def __init__(self, db: Database, settings: SettingsService, bootstrap: Bootstrap) -> None:
        self.db = db
        self.settings = settings
        self.bootstrap = bootstrap
        self._task: asyncio.Task[None] | None = None

    @property
    def backup_dir(self) -> Path:
        return self.bootstrap.backup_dir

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
        files = sorted(self.backup_dir.glob("stream-hub-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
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
        files = sorted(self.backup_dir.glob("stream-hub-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            with contextlib.suppress(OSError):
                old.unlink()
