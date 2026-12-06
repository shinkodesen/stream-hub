"""Transcript text files."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stream_hub.bus import EventBus
from stream_hub.config import Bootstrap
from stream_hub.db import Database
from stream_hub.models import EventKind, HubEvent, Platform, iso
from stream_hub.settings import SettingsService
from stream_hub.transcripts import TranscriptFiles

T0 = datetime(2026, 12, 6, 19, 2, 8, tzinfo=timezone.utc)


def voice(text: str, ts: datetime, session_id: int | None = None, **payload: object) -> HubEvent:
    return HubEvent(
        ts=ts, session_id=session_id, platform=Platform.HUB, kind=EventKind.TRANSCRIPT,
        payload={"text": text, **payload},
    )


@pytest.fixture
async def files(tmp_path: Path):
    db = Database(":memory:")
    await db.open()
    bootstrap = Bootstrap(path=tmp_path / "hub.toml", data_dir=tmp_path / "data")
    settings = SettingsService(db, EventBus(), bootstrap)
    await settings.load()
    yield TranscriptFiles(db, settings, bootstrap)
    await db.close()


async def test_session_file_appends_lines(files: TranscriptFiles):
    sid = await files.db.create_session(iso(T0))
    await files.handle(voice("Alright chat,   third attempt.", T0, sid))
    await files.handle(voice("Thanks for the follow!", T0 + timedelta(seconds=16), sid))

    [path] = list(files.folder().glob("*.txt"))
    local = T0.astimezone()
    assert path.name == f"{local:%Y-%m-%d_%H%M}_session-{sid}.txt"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith(f"Stream Hub transcript · Session {sid} · started")
    assert lines[1] == ""
    assert lines[2] == f"[{local:%H:%M:%S}] Alright chat, third attempt."
    assert lines[3] == f"[{(T0 + timedelta(seconds=16)).astimezone():%H:%M:%S}] Thanks for the follow!"


async def test_outside_session_and_skips(files: TranscriptFiles):
    await files.handle(voice("not live yet", T0))
    await files.handle(voice("mumble", T0, hidden=True))
    await files.handle(voice("   ", T0))
    [path] = list(files.folder().glob("*.txt"))
    assert path.name == f"{T0.astimezone():%Y-%m-%d}_no-session.txt"
    assert path.read_text(encoding="utf-8").count("\n[") == 1

    await files.settings.update("transcription", {"save_outside_sessions": False})
    await files.handle(voice("still not live", T0 + timedelta(days=1)))
    assert len(list(files.folder().glob("*.txt"))) == 1


async def test_disabled_and_no_timestamps(files: TranscriptFiles, tmp_path: Path):
    await files.settings.update("transcription", {"save_text_files": False})
    await files.handle(voice("hello", T0))
    assert not files.folder().exists()

    custom = tmp_path / "My Transcripts"
    await files.settings.update(
        "transcription", {"save_text_files": True, "include_timestamps": False, "text_folder": str(custom)}
    )
    await files.handle(voice("hello", T0))
    [path] = list(custom.glob("*.txt"))
    assert path.read_text(encoding="utf-8").splitlines()[-1] == "hello"


async def test_rewrite_session_from_database(files: TranscriptFiles):
    sid = await files.db.create_session(iso(T0))
    for i, text in enumerate(["one", "two", "three"]):
        await files.db.store_event(voice(text, T0 + timedelta(seconds=i), sid, hidden=(text == "two")))
    path = await files.write_session(sid)
    body = path.read_text(encoding="utf-8")
    assert "one" in body and "three" in body and "two" not in body
    with pytest.raises(KeyError):
        await files.write_session(999)


def test_relative_folder_rejected(client: TestClient):
    r = client.put("/api/settings/transcription", json={"text_folder": "relative/path"})
    assert r.status_code == 422 and "text_folder" in r.json()["errors"]


def test_live_pipeline_writes_file(client: TestClient):
    client.post("/api/dev/fake-event", json={"kind": "twitch_live"})
    client.post("/api/dev/fake-event", json={"kind": "transcript"})
    folder = Path(client.get("/api/transcripts").json()["folder"])
    [path] = list(folder.glob("*_session-1.txt"))
    assert path.read_text(encoding="utf-8").count("\n[") == 1

    r = client.post("/api/sessions/1/transcript-file")
    assert r.status_code == 200 and r.json()["name"] == path.name
    assert client.post("/api/sessions/42/transcript-file").status_code == 404
