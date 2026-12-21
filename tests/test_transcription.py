"""The transcription connector, Hub wiring and API, with a fake worker."""

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from stream_hub.app import create_app
from stream_hub.bus import EventBus
from stream_hub.config import Bootstrap
from stream_hub.db import Database
from stream_hub.models import ConnectorState
from stream_hub.settings import SettingsService
from stream_hub.status import StatusRegistry
from stream_hub.transcription import connector as connector_mod
from stream_hub.transcription import probe
from stream_hub.transcription.connector import TranscriptionConnector
from stream_hub.transcription.protocol import WorkerConfig

from conftest import BASE_URL, LOCAL

READY = {"type": "ready", "model": "large-v3-turbo", "device": "cuda", "compute_type": "float16",
         "input": "Microphone (USB)", "gpu": {"cuda_devices": 1, "name": "RTX 4070"}, "warning": None}


def segment(text: str, start: str = "2026-12-06T19:02:08.300Z", logprob: float = -0.2, no_speech: float = 0.01) -> dict:
    return {"type": "segment", "start_ts": start, "end_ts": "2026-12-06T19:02:10.000Z", "text": text,
            "words": [{"word": " hi", "start": 0.0, "end": 0.3, "p": 0.9}],
            "avg_logprob": logprob, "no_speech_prob": no_speech}


class FakeWorker:
    """Plays scripted messages. With hold=True it stays "running" until stopped."""

    instances: list["FakeWorker"] = []

    def __init__(self, config: WorkerConfig, script: list[dict], hold: bool = True, returncode: int = 1) -> None:
        self.config = config
        self.script = script
        self.hold = hold
        self.returncode: int | None = None
        self._final_code = returncode
        self.last_stderr = ["Traceback: boom"]
        self.started = self.stopped = False
        self._release = asyncio.Event()
        FakeWorker.instances.append(self)

    async def start(self) -> None:
        self.started = True

    async def messages(self):
        for msg in self.script:
            yield msg
            await asyncio.sleep(0)
        if self.hold:
            await self._release.wait()
        self.returncode = self._final_code

    async def stop(self) -> None:
        self.stopped = True
        self._release.set()


def factory(script: list[dict], **kw: Any):
    return lambda cfg: FakeWorker(cfg, list(script), **kw)


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connector_mod, "extra_installed", lambda: True)
    FakeWorker.instances.clear()


@pytest.fixture
async def env(tmp_path: Path):
    db = Database(":memory:")
    await db.open()
    bus = EventBus()
    settings = SettingsService(db, bus, Bootstrap(path=tmp_path / "hub.toml", data_dir=tmp_path / "data"))
    await settings.load()
    status = StatusRegistry(bus)
    events: list = []
    notices: list = []

    async def on_event(e):
        events.append(e)

    async def on_notice(d):
        notices.append(d)

    bus.on_event(on_event)
    bus.on_notice("transcription", on_notice)
    yield db, bus, settings, status, events, notices
    await db.close()


async def wait_for(cond, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def state(status: StatusRegistry) -> dict:
    return next(s for s in status.snapshot() if s["name"] == "transcription")


async def test_disabled_by_default(env):
    db, bus, settings, status, *_ = env
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory([READY]))
    await conn.start()
    await wait_for(lambda: state(status)["state"] == "disabled")
    assert "Turned off" in state(status)["detail"]
    assert FakeWorker.instances == []
    await conn.stop()


async def test_publishes_segments_and_processing_notices(env):
    db, bus, settings, status, events, notices = env
    await settings.update("transcription", {"enabled": True, "model": "large-v3", "language": "de"})
    script = [
        {"type": "loading", "detail": "Loading large-v3 on the GPU…"},
        READY,
        {"type": "processing", "start_ts": "2026-12-06T19:02:08.300Z", "end_ts": "2026-12-06T19:02:10.000Z"},
        segment("Alright chat, third attempt."),
        {"type": "idle"},
        {"type": "processing", "start_ts": "2026-12-06T19:02:11.000Z"},
        segment("mmm", "2026-12-06T19:02:11.000Z", logprob=-1.6),
        segment("[music]", "2026-12-06T19:02:12.000Z", no_speech=0.9),
        segment("   ", "2026-12-06T19:02:13.000Z"),
        {"type": "idle"},
    ]
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory(script))
    await conn.start()
    await wait_for(lambda: len(events) == 3 and len(notices) == 4)

    worker = FakeWorker.instances[0]
    assert worker.config.model == "large-v3" and worker.config.language == "de"
    s = state(status)
    assert s["state"] == "connected"
    assert s["detail"] == "large-v3-turbo on RTX 4070 · Microphone (USB)"
    assert conn.info["gpu"]["name"] == "RTX 4070"

    first, low, music = events
    assert first.kind == "transcript" and first.platform == "hub"
    assert first.payload["text"] == "Alright chat, third attempt."
    assert first.payload["hidden"] is False
    assert first.ts.isoformat().startswith("2026-12-06T19:02:08.300")
    assert first.payload["words"][0]["word"] == " hi"
    assert low.payload["hidden"] is True and music.payload["hidden"] is True
    assert [n["processing"] for n in notices] == [True, False, True, False]
    assert notices[0]["since"] == "2026-12-06T19:02:08.300Z"

    await conn.stop()
    assert worker.stopped and not conn.processing


async def test_thresholds_apply_live_and_worker_settings_restart(env):
    db, bus, settings, status, events, _ = env
    await settings.update("transcription", {"enabled": True})
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory([READY]))
    await conn.start()
    await wait_for(lambda: state(status)["state"] == "connected")

    await settings.update("transcription", {"hide_logprob_below": -0.1, "include_timestamps": False})
    await asyncio.sleep(0.05)
    assert len(FakeWorker.instances) == 1  # no restart
    assert conn.is_hidden(-0.2, 0.0) is True

    await settings.update("transcription", {"input_device": "Line In (Windows WASAPI)"})
    await wait_for(lambda: len(FakeWorker.instances) == 2)
    assert FakeWorker.instances[0].stopped
    assert FakeWorker.instances[1].config.input_device == "Line In (Windows WASAPI)"

    await settings.update("transcription", {"enabled": False})
    await wait_for(lambda: state(status)["state"] == "disabled")
    assert FakeWorker.instances[1].stopped
    await conn.stop()


async def test_lighter_gpu_mode(env):
    db, bus, settings, status, *_ = env
    await settings.update("transcription", {"enabled": True, "beam_size": 5, "max_segment_seconds": 30})
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory([READY]))
    await conn.start()
    await wait_for(lambda: state(status)["state"] == "connected")
    cfg = FakeWorker.instances[0].config
    assert (cfg.beam_size, cfg.max_segment_seconds, cfg.gpu_compute_type) == (5, 30, "float16")

    await settings.update("transcription", {"light_gpu": True})  # restarts the worker
    await wait_for(lambda: len(FakeWorker.instances) == 2)
    cfg = FakeWorker.instances[1].config
    assert (cfg.beam_size, cfg.max_segment_seconds, cfg.gpu_compute_type) == (1, 15, "int8_float16")

    await settings.update("transcription", {"max_segment_seconds": 10})  # shorter limits are kept
    await wait_for(lambda: len(FakeWorker.instances) == 3)
    assert FakeWorker.instances[2].config.max_segment_seconds == 10
    await conn.stop()


async def test_runs_only_while_live(env):
    db, bus, settings, status, *_ = env
    await settings.update("transcription", {"enabled": True})
    live = {"on": False}
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory([READY]), is_live=lambda: live["on"])
    await conn.start()
    await wait_for(lambda: state(status)["state"] == "disabled")
    assert state(status)["detail"] == "Waiting for the stream to go live"
    assert FakeWorker.instances == []

    live["on"] = True
    await bus.notify("live_state", {})
    await wait_for(lambda: state(status)["state"] == "connected")
    await bus.notify("live_state", {})  # another platform going live doesn't restart it
    await asyncio.sleep(0.05)
    assert len(FakeWorker.instances) == 1 and not FakeWorker.instances[0].stopped

    live["on"] = False
    await bus.notify("live_state", {})
    await wait_for(lambda: state(status)["state"] == "disabled")
    assert FakeWorker.instances[0].stopped

    await settings.update("transcription", {"only_while_live": False})
    await wait_for(lambda: state(status)["state"] == "connected")
    assert len(FakeWorker.instances) == 2
    await conn.stop()


async def test_crash_restarts_and_gpu_crash_falls_back_to_cpu(env):
    db, bus, settings, status, *_ = env
    await settings.update("transcription", {"enabled": True})
    scripts = iter([
        [{"type": "stage", "stage": "gpu_warmup"}],  # dies while warming up on the GPU
        [READY],  # then dies after starting
        [READY],
    ])
    conn = TranscriptionConnector(
        bus, status, settings,
        worker_factory=lambda cfg: FakeWorker(cfg, next(scripts), hold=len(FakeWorker.instances) >= 2),
    )
    conn._backoff = 0.01
    await conn.start()
    await wait_for(lambda: len(FakeWorker.instances) == 2)
    assert FakeWorker.instances[0].config.force_cpu is False
    assert FakeWorker.instances[1].config.force_cpu is True
    conn._backoff = 0.01
    await wait_for(lambda: len(FakeWorker.instances) == 3, timeout=10)
    await wait_for(lambda: state(status)["state"] == "connected")
    await conn.stop()


async def test_crash_detail_and_fatal_errors(env):
    db, bus, settings, status, *_ = env
    await settings.update("transcription", {"enabled": True})
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory([READY], hold=False))
    await conn.start()
    await wait_for(lambda: state(status)["state"] == "disconnected")
    detail = state(status)["detail"]
    assert "stopped unexpectedly (exit code 1): Traceback: boom" in detail and "Retrying in" in detail
    await conn.stop()

    conn2 = TranscriptionConnector(
        bus, status, settings,
        worker_factory=factory([{"type": "error", "message": "Transcription isn't installed.", "fatal": True}]),
    )
    await conn2.start()
    await wait_for(lambda: state(status)["state"] == "error")
    assert state(status)["detail"] == "Transcription isn't installed."
    await asyncio.sleep(0.05)
    assert not conn2.running  # not retried
    await conn2.stop()


async def test_not_installed(env, monkeypatch: pytest.MonkeyPatch):
    db, bus, settings, status, *_ = env
    monkeypatch.setattr(connector_mod, "extra_installed", lambda: False)
    await settings.update("transcription", {"enabled": True})
    conn = TranscriptionConnector(bus, status, settings, worker_factory=factory([READY]))
    await conn.start()
    await wait_for(lambda: state(status)["state"] == "error")
    assert "uv sync --extra transcription" in state(status)["detail"]
    assert FakeWorker.instances == []
    await conn.stop()


async def test_ready_detail_with_cpu_warning():
    detail = TranscriptionConnector.ready_detail(
        {"model": "small.en", "device": "cpu", "input": "Mic", "warning": "No CUDA GPU found. Using the CPU instead."}
    )
    assert detail == "small.en on CPU · Mic. No CUDA GPU found. Using the CPU instead."


# ----- through the app -------------------------------------------------------------


@pytest.fixture
def app_client(bootstrap: Bootstrap, secrets):
    app = create_app(bootstrap, secrets=secrets)
    app.state.hub.transcription.worker_factory = factory(
        [READY, {"type": "processing", "start_ts": "2026-12-06T19:02:08.300Z"}, segment("hello chat"),
         segment("uh", "2026-12-06T19:02:09.000Z", logprob=-3.0)]
    )
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        yield c


def test_app_publishes_and_stores_voice(app_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("stream_hub.api.transcription.missing_modules", lambda: [])
    hub = app_client.app.state.hub
    r = app_client.put("/api/settings/transcription", json={"enabled": True, "input_device": "Mic (MME)", "only_while_live": False})
    assert r.status_code == 200
    assert r.json()["values"]["input_device"] == "Mic (MME)"
    assert "input_device" not in [f["name"] for f in r.json()["fields"]]  # picked from the device list instead

    deadline = time.monotonic() + 5
    while len([e for e in app_client.get("/api/feed").json() if e["kind"] == "transcript"]) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    voice = [e for e in app_client.get("/api/feed").json() if e["kind"] == "transcript"]
    assert [(v["payload"]["text"], v["payload"]["hidden"]) for v in voice] == [("hello chat", False), ("uh", True)]

    info = app_client.get("/api/transcription").json()
    assert info["installed"] is True and info["enabled"] is True
    assert info["running"]["model"] == "large-v3-turbo"
    assert info["processing"] is True  # no idle yet
    assert app_client.get("/api/snapshot").json()["transcribing"] is True
    assert hub.transcription.running


def test_language_validation(client: TestClient):
    r = client.put("/api/settings/transcription", json={"language": "english"})
    assert r.status_code == 422 and "language" in r.json()["errors"]
    r = client.put("/api/settings/transcription", json={"language": " DE "})
    assert r.json()["values"]["language"] == "de"


def test_devices_and_gpu_check_without_extra(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(probe, "missing_modules", lambda: ["faster_whisper"])
    r = client.get("/api/transcription/devices").json()
    assert r["installed"] is False and r["devices"] == []
    r = client.post("/api/transcription/gpu-check").json()
    assert r["installed"] is False and "uv sync --extra transcription" in r["error"]


def test_devices_and_gpu_check_with_probe(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    async def fake_probe(kind: str, timeout: float) -> dict:
        if kind == "devices":
            return {"installed": True, "devices": [{"id": "Mic (MME)", "name": "Mic", "hostapi": "MME",
                                                     "channels": 1, "samplerate": 44100.0, "default": True}]}
        return {"installed": True, "gpu": {"cuda_devices": 1, "name": "RTX 4070", "vram_free_mb": 9000}}

    monkeypatch.setattr(probe, "run_probe", fake_probe)
    assert client.get("/api/transcription/devices").json()["devices"][0]["id"] == "Mic (MME)"
    assert client.post("/api/transcription/gpu-check").json()["gpu"]["name"] == "RTX 4070"


async def test_probe_times_out_and_reports_bad_output(monkeypatch: pytest.MonkeyPatch):
    import subprocess

    monkeypatch.setattr(probe, "missing_modules", lambda: [])

    def slow(*a, **kw):
        raise subprocess.TimeoutExpired("probe", 1)

    monkeypatch.setattr(subprocess, "run", slow)
    r = await probe.run_probe("gpu", 1)
    assert r["error"] == "The check took longer than 1 seconds"

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, "", "ImportError: x\n"))
    r = await probe.run_probe("devices", 1)
    assert r["error"] == "The check failed: ImportError: x"


def test_real_worker_blocked_in_tests(client: TestClient):
    """The autouse guard keeps the real transcriber (microphone, GPU) from starting."""
    hub = client.app.state.hub
    client.put("/api/settings/transcription", json={"enabled": True, "only_while_live": False})
    deadline = time.monotonic() + 5
    while True:
        s = next(s for s in client.get("/api/snapshot").json()["status"] if s["name"] == "transcription")
        if s["state"] in ("disconnected", "error"):
            break
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert s["state"] == "error" or "blocked" in s["detail"] or "installed" in s["detail"]
    assert hub.transcription.info == {}
