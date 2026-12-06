import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from obs_fake import FakeObs
from test_twitch_eventsub import until
from websockets.asyncio.server import serve

from conftest import BASE_URL
from stream_hub.app import Hub, create_app
from stream_hub.config import Bootstrap
from stream_hub.connectors.obs import (
    EVENT_SUBSCRIPTIONS,
    SUB_INPUT_VOLUME_METERS,
    meter_level,
    output_state,
    peak_db,
)
from stream_hub.models import HubEvent
from stream_hub.secret_store import MemorySecretStore


class Env:
    def __init__(self, hub: Hub, obs: FakeObs, api: httpx.AsyncClient, secrets: MemorySecretStore) -> None:
        self.hub, self.obs, self.api, self.secrets = hub, obs, api, secrets
        self.notices: dict[str, list[dict[str, Any]]] = {"obs": [], "obs.stats": [], "obs.meter": []}
        self.events: list[HubEvent] = []
        for name, items in self.notices.items():
            hub.bus.on_notice(name, self._collector(items))

        async def on_event(e: HubEvent) -> None:
            self.events.append(e)

        hub.bus.on_event(on_event)

    @staticmethod
    def _collector(items: list[dict[str, Any]]) -> Any:
        async def collect(data: dict[str, Any]) -> None:
            items.append(data)

        return collect

    def status(self) -> dict[str, Any]:
        return next(s for s in self.hub.status.snapshot() if s["name"] == "obs")

    async def connected(self) -> None:
        await until(lambda: self.status()["state"] == "connected")


async def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str | None = None,
                   stored_password: str | None = None) -> AsyncIterator[Env]:
    obs = FakeObs(password)
    async with serve(obs.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("STREAM_HUB_OBS_URL", f"ws://127.0.0.1:{port}")
        secrets = MemorySecretStore()
        if stored_password:
            secrets.set("obs_password", stored_password)
        bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
        app = create_app(bootstrap, secrets=secrets)
        hub: Hub = app.state.hub
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as api:
            env = Env(hub, obs, api, secrets)  # collects notices from before the hub connects
            await hub.start()
            try:
                yield env
            finally:
                await hub.stop()


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async for e in make_env(tmp_path, monkeypatch):
        yield e


@pytest.fixture
async def auth_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async for e in make_env(tmp_path, monkeypatch, password="hunter2"):
        yield e


# ----- helpers ---------------------------------------------------------------


def test_helpers():
    assert output_state("OBS_WEBSOCKET_OUTPUT_STARTED", True) == "on"
    assert output_state("OBS_WEBSOCKET_OUTPUT_STOPPED", False) == "off"
    assert output_state("OBS_WEBSOCKET_OUTPUT_RECONNECTING", True) == "reconnecting"
    assert output_state(None, True) == "on"
    assert peak_db([[0.1, 1.0, 1.0], [0.1, 0.5, 0.5]]) == 0.0
    assert peak_db([]) is None
    assert meter_level(None) == 0.0 and meter_level(-60) == 0.0 and meter_level(-30) == 0.5 and meter_level(3) == 1.0
    assert EVENT_SUBSCRIPTIONS & SUB_INPUT_VOLUME_METERS


# ----- connection ------------------------------------------------------------


async def test_connects_and_loads_state(env: Env):
    await env.connected()
    assert env.status()["detail"] == "Connected to OBS 30.2.0 (WebSocket 5.5.0)"
    assert env.obs.identify is not None
    assert env.obs.identify["rpcVersion"] == 1 and "authentication" not in env.obs.identify
    assert env.obs.identify["eventSubscriptions"] & SUB_INPUT_VOLUME_METERS

    state = (await env.api.get("/api/obs")).json()
    assert state["connected"] is True
    assert [s["name"] for s in state["scenes"]] == ["Starting", "Game", "Ending"]  # OBS's top-to-bottom order
    game = next(s for s in state["scenes"] if s["name"] == "Game")
    assert [i["name"] for i in game["items"]] == ["Alerts", "Webcam", "Game Capture"]
    assert state["current_scene"] == "Starting"
    assert {i["name"] for i in state["inputs"]} == {"Mic/Aux", "Desktop Audio"}  # audio inputs only
    assert state["mic"] == {"name": "Mic/Aux", "found": True, "muted": False}
    assert state["replay"]["available"] and state["replay"]["active"]
    assert state["stream"]["active"] is False and state["record"]["active"] is False
    assert state["prefs"]["confirm_stream_controls"] is True

    snapshot = (await env.api.get("/api/snapshot")).json()
    assert snapshot["obs"]["connected"] is True
    assert env.notices["obs"][-1]["connected"] is True


async def test_events_update_state_without_feed_rows(env: Env):
    await env.connected()
    obs = env.hub.obs
    await env.obs.emit("CurrentProgramSceneChanged", {"sceneName": "Game"})
    await env.obs.emit("InputMuteStateChanged", {"inputName": "Mic/Aux", "inputMuted": True})
    await env.obs.emit("SceneItemEnableStateChanged", {"sceneName": "Game", "sceneItemId": 3, "sceneItemEnabled": True})
    await env.obs.emit("StreamStateChanged", {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"})
    await env.obs.emit("RecordStateChanged", {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"})
    await env.obs.emit("ReplayBufferSaved", {"savedReplayPath": "C:/Videos/r.mkv"})
    await until(lambda: obs.last_replay is not None)

    assert obs.current_scene == "Game"
    assert obs.inputs["Mic/Aux"]["muted"] is True
    assert next(i for i in obs.scene_items["Game"] if i["id"] == 3)["enabled"] is True
    assert obs.stream["active"] and obs.stream["state"] == "on"
    assert obs.record["active"]
    last = env.notices["obs"][-1]
    assert last["current_scene"] == "Game" and last["mic"]["muted"] is True
    assert last["last_replay"]["path"] == "C:/Videos/r.mkv"
    assert env.events == []  # OBS changes stay out of the chat feed


async def test_structure_changes_reload(env: Env):
    await env.connected()
    env.obs.scenes["BRB"] = [{"sceneItemId": 9, "sourceName": "BRB Text", "sceneItemEnabled": True, "inputKind": "text", "isGroup": None, "sceneItemIndex": 0}]
    env.obs.scene_order.append("BRB")
    await env.obs.emit("SceneCreated", {"sceneName": "BRB", "isGroup": False})
    await until(lambda: "BRB" in env.hub.obs.scenes)
    assert env.hub.obs.scenes[0] == "BRB"
    assert env.hub.obs.scene_items["BRB"][0]["name"] == "BRB Text"

    env.obs.scenes["Game"].append({"sceneItemId": 4, "sourceName": "Chat Box", "sceneItemEnabled": True, "inputKind": "browser_source", "isGroup": None, "sceneItemIndex": 3})
    await env.obs.emit("SceneItemCreated", {"sceneName": "Game", "sourceName": "Chat Box", "sceneItemId": 4})
    await until(lambda: env.hub.obs.scene_items["Game"][0]["name"] == "Chat Box")

    env.obs.inputs["Music"] = {"kind": "wasapi_process_output_capture", "muted": True}
    await env.obs.emit("InputCreated", {"inputName": "Music"})
    await until(lambda: "Music" in env.hub.obs.inputs)
    assert env.hub.obs.inputs["Music"]["muted"] is True


async def test_mic_meter_is_throttled(env: Env):
    await env.connected()
    meters = {"inputs": [
        {"inputName": "Desktop Audio", "inputLevelsMul": [[0.5, 0.9, 0.9]]},
        {"inputName": "Mic/Aux", "inputLevelsMul": [[0.01, 0.0316, 0.0316], [0.01, 0.02, 0.02]]},
    ]}
    for _ in range(5):
        await env.obs.emit("InputVolumeMeters", meters)
    await until(lambda: len(env.notices["obs.meter"]) >= 1)
    await asyncio.sleep(0.05)
    assert len(env.notices["obs.meter"]) == 1  # 5 bursts within 100 ms -> one update
    meter = env.notices["obs.meter"][0]
    assert meter["input"] == "Mic/Aux" and meter["db"] == -30.0 and meter["level"] == 0.5

    # A named mic source wins over OBS's default.
    await env.hub.settings.update("obs", {"mic_input": "desktop audio"})
    assert env.hub.obs.mic_name == "Desktop Audio"
    await asyncio.sleep(0.11)
    await env.obs.emit("InputVolumeMeters", meters)
    await until(lambda: len(env.notices["obs.meter"]) == 2)
    assert env.notices["obs.meter"][1]["input"] == "Desktop Audio"
    assert env.status()["state"] == "connected"


async def test_stats_warnings_follow_thresholds(env: Env):
    await env.connected()
    obs = env.hub.obs
    await until(lambda: obs.stats is not None)
    assert obs.warnings == []

    env.obs.stats.update(renderTotalFrames=1100, renderSkippedFrames=5, outputTotalFrames=1100,
                         outputSkippedFrames=0, cpuUsage=95.0)
    await obs._poll_stats()
    keys = {w["key"] for w in obs.warnings}
    assert keys == {"render", "cpu"}
    assert obs.stats["render_lag_pct"] == 5.0 and obs.stats["encoding_lag_pct"] == 0.0
    assert obs.stats["dropped_pct"] is None  # not streaming
    assert env.notices["obs.stats"][-1]["warnings"] == obs.warnings

    # Thresholds apply live, without reconnecting.
    connections = sum(1 for r, _ in env.obs.requests if r == "GetVersion")
    await env.hub.settings.update("obs", {"warn_cpu_percent": 0, "warn_render_lag_percent": 10})
    assert obs.warnings == []
    assert env.notices["obs.stats"][-1]["warnings"] == []
    await asyncio.sleep(0.05)
    assert sum(1 for r, _ in env.obs.requests if r == "GetVersion") == connections

    # Dropped frames while streaming.
    env.obs.streaming = True
    await env.obs.emit("StreamStateChanged", {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"})
    await until(lambda: obs.stream["active"])
    env.obs.stream_frames.update(outputTotalFrames=100, outputSkippedFrames=0)
    await obs._poll_stats()
    env.obs.stream_frames.update(outputTotalFrames=300, outputSkippedFrames=10)
    await obs._poll_stats()
    assert obs.stats["dropped_pct"] == 5.0 and obs.stats["dropped_frames"] == 10
    assert obs.stats["stream_timecode"] == "00:01:00.000"
    assert [w["key"] for w in obs.warnings] == ["dropped"]


async def test_disconnect_clears_state_and_reconnects(env: Env):
    await env.connected()
    await env.obs.drop_clients()
    await until(lambda: env.status()["state"] == "disconnected")
    assert env.hub.obs.scenes == [] and env.notices["obs"][-1]["connected"] is False
    await until(lambda: env.status()["state"] == "connected", timeout=5)  # base backoff is 1s
    assert env.hub.obs.scenes


async def test_reconnect_on_connection_settings_only(env: Env):
    await env.connected()
    await env.hub.settings.update("obs", {"enabled": False})
    await until(lambda: env.status()["state"] == "disabled")
    assert env.hub.obs.is_connected is False
    await env.hub.settings.update("obs", {"enabled": True})
    await env.connected()


async def test_not_running_is_quiet_and_stop_is_prompt(tmp_path: Path, secrets: MemorySecretStore):
    bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
    app = create_app(bootstrap, secrets=secrets)  # conftest points OBS at a closed port
    hub: Hub = app.state.hub
    await hub.start()
    try:
        status = lambda: next(s for s in hub.status.snapshot() if s["name"] == "obs")  # noqa: E731
        await until(lambda: status()["state"] == "disconnected")
        assert "OBS isn't running" in status()["detail"] and "every 5s" in status()["detail"]
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as api:
            assert (await api.get("/api/obs")).json()["connected"] is False
    finally:
        started = time.monotonic()
        await hub.stop()
        assert time.monotonic() - started < 2


async def test_password_required_then_accepted(auth_env: Env):
    await until(lambda: auth_env.status()["state"] == "error")
    assert "asks for a password" in auth_env.status()["detail"]
    r = await auth_env.api.put("/api/secrets/obs_password", json={"value": "hunter2"})
    assert r.status_code == 200
    await auth_env.connected()
    assert auth_env.obs.identify is not None and "authentication" in auth_env.obs.identify


async def test_wrong_password(auth_env: Env):
    await until(lambda: auth_env.status()["state"] == "error")
    await auth_env.api.put("/api/secrets/obs_password", json={"value": "wrong"})
    await until(lambda: "rejected the password" in (auth_env.status()["detail"] or ""))
    assert auth_env.status()["state"] == "error"


async def test_stop_while_connected_is_prompt(env: Env):
    await env.connected()
    started = time.monotonic()
    await env.hub.obs.stop()
    assert time.monotonic() - started < 2
    assert env.hub.obs.is_connected is False
