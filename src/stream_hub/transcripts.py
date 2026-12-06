"""Voice transcript text files.

One file per session, appended as segments arrive:

    Stream Hub transcript · Session 3 · started Sat 6 Dec 2026, 19:00

    [19:02:08] Alright chat, third attempt on this boss.
    [19:02:24] Oh, welcome in, thanks for the follow.

Voice outside a session goes to a file per day (optional). Times are local.
Low-confidence (hidden) segments are skipped. A session's file can be
rewritten from the database, e.g. after changing the folder.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

from .config import Bootstrap
from .db import Database
from .models import EventKind, HubEvent, parse_iso
from .settings import SettingsService

log = logging.getLogger(__name__)


def _local(ts: datetime) -> datetime:
    return ts.astimezone()


class TranscriptFiles:
    def __init__(self, db: Database, settings: SettingsService, bootstrap: Bootstrap) -> None:
        self.db = db
        self.settings = settings
        self.bootstrap = bootstrap
        self._session_starts: dict[int, datetime] = {}
        self._lock = asyncio.Lock()

    # ----- paths and formatting ---------------------------------------------

    def folder(self) -> Path:
        custom = self.settings.transcription.text_folder
        return Path(custom) if custom else self.bootstrap.data_dir / "transcripts"

    async def _session_start(self, session_id: int) -> datetime | None:
        if session_id not in self._session_starts:
            row = await self.db.get_session(session_id)
            if row is None:
                return None
            self._session_starts[session_id] = parse_iso(row["started_at"])
        return self._session_starts[session_id]

    async def path_for(self, session_id: int | None, ts: datetime) -> tuple[Path, str] | None:
        """File path and header for a segment, or None if it shouldn't be saved."""
        if session_id is not None:
            start = await self._session_start(session_id)
            if start is not None:
                local = _local(start)
                name = f"{local:%Y-%m-%d_%H%M}_session-{session_id}.txt"
                header = f"Stream Hub transcript · Session {session_id} · started {local:%a %d %b %Y, %H:%M}"
                return self.folder() / name, header
        if not self.settings.transcription.save_outside_sessions:
            return None
        local = _local(ts)
        name = f"{local:%Y-%m-%d}_no-session.txt"
        header = f"Stream Hub transcript · {local:%a %d %b %Y} · voice outside a stream"
        return self.folder() / name, header

    def format_line(self, ts: datetime, text: str) -> str:
        text = " ".join(text.split())
        if self.settings.transcription.include_timestamps:
            return f"[{_local(ts):%H:%M:%S}] {text}"
        return text

    # ----- writing ----------------------------------------------------------

    async def handle(self, event: HubEvent) -> None:
        """Bus handler: append final, visible transcript segments."""
        if event.kind != EventKind.TRANSCRIPT or not self.settings.transcription.save_text_files:
            return
        text = str(event.payload.get("text", "")).strip()
        if not text or event.payload.get("hidden"):
            return
        target = await self.path_for(event.session_id, event.ts)
        if target is None:
            return
        path, header = target
        line = self.format_line(event.ts, text)
        async with self._lock:
            await asyncio.to_thread(_append, path, header, line)

    async def write_session(self, session_id: int) -> Path:
        """Rewrite a session's file from the database."""
        target = await self.path_for(session_id, datetime.now().astimezone())
        if target is None or await self.db.get_session(session_id) is None:
            raise KeyError(session_id)
        path, header = target
        segments = await self.db.transcript_segments(session_id)
        lines = [self.format_line(parse_iso(s["start_ts"]), s["text"]) for s in segments if s["text"].strip()]
        async with self._lock:
            await asyncio.to_thread(_rewrite, path, header, lines)
        log.info("Wrote %d transcript line(s) to %s", len(lines), path)
        return path


def _append(path: Path, header: str, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", encoding="utf-8") as fh:
        if new:
            fh.write(f"{header}\n\n")
        fh.write(f"{line}\n")


def _rewrite(path: Path, header: str, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"{header}\n\n" + "".join(f"{line}\n" for line in lines), encoding="utf-8")
    tmp.replace(path)
