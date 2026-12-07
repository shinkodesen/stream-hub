import asyncio
import contextlib
import io
import json
import re
import socket
import time
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from obs_fake import FakeObs
from test_streamerbot import FakeStreamerbot
from test_twitch_eventsub import until
from touchportal_fake import FakeTouchPortal
from websockets.asyncio.server import serve

from conftest import BASE_URL
from stream_hub.app import Hub, create_app
from stream_hub.config import Bootstrap
from stream_hub.connectors import touchportal as tp_connector
from stream_hub.models import EventKind, HubEvent, Platform, User
from stream_hub.secret_store import MemorySecretStore
from stream_hub.touchportal import entry as tp


class Env:
    def __init__(self, hub: Hub, fake: FakeTouchPortal, api: httpx.AsyncClient) -> None:
        self.hub, self.tp, self.api = hub, fake, api
        self.obs: FakeObs | None = None
        self.sb: FakeStreamerbot | None = None

    def status(self) -> dict[str, Any]:
        return next(s for s in self.hub.status.snapshot() if s["name"] == "touchportal")

    async def connected(self) -> None:
        await until(lambda: self.status()["state"] == "connected")

    async def enable(self) -> None:
        await self.hub.settings.update("touchportal", {"enabled": True})
        await self.connected()
        await until(lambda: tp.S_LAST_ERROR in self.tp.states())  # the initial publish finished


def user(name: str, platform: Platform = Platform.TWITCH) -> User:
    return User(id=name, login=name.lower(), display_name=name, platform=platform)


async def publish(hub: Hub, kind: EventKind, name: str | None = None, platform: Platform = Platform.TWITCH,
                  **payload: Any) -> None:
    await hub.bus.publish(HubEvent(platform=platform, kind=kind, user=user(name, platform) if name else None,
                                   payload=payload))


@contextlib.asynccontextmanager
async def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, with_obs: bool = False,
                   with_sb: bool = False, fake: FakeTouchPortal | None = None) -> AsyncIterator[Env]:
    fake = fake or FakeTouchPortal()
    port = await fake.start()
    monkeypatch.setenv("STREAM_HUB_TOUCHPORTAL_ADDR", f"127.0.0.1:{port}")
    async with contextlib.AsyncExitStack() as stack:
        obs = sb = None
        if with_obs:
            obs = FakeObs()
            server = await stack.enter_async_context(serve(obs.handler, "127.0.0.1", 0))
            monkeypatch.setenv("STREAM_HUB_OBS_URL", f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
        if with_sb:
            sb = FakeStreamerbot()
            server = await stack.enter_async_context(serve(sb.handler, "127.0.0.1", 0))
            monkeypatch.setenv("STREAM_HUB_STREAMERBOT_URL", f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/")
        bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
        app = create_app(bootstrap, secrets=MemorySecretStore())
        hub: Hub = app.state.hub
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as api:
            await hub.start()
            env = Env(hub, fake, api)
            env.obs, env.sb = obs, sb
            try:
                yield env
            finally:
                await hub.stop()
                await fake.close()


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async with make_env(tmp_path, monkeypatch) as e:
        yield e


@pytest.fixture
async def full_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async with make_env(tmp_path, monkeypatch, with_obs=True, with_sb=True) as e:
        await until(lambda: e.hub.obs.is_connected and e.hub.streamerbot.is_connected)
        await e.enable()
        yield e


# ----- entry.tp and .tpp ------------------------------------------------------------


def test_entry_matches_what_the_connector_handles():
    entry = tp.build_entry()
    assert entry["id"] == tp.PLUGIN_ID and entry["api"] == 10
    assert not any(k.startswith("plugin_start_cmd") for k in entry)  # the hub runs on its own
    [category] = entry["categories"]
    assert {"id", "name", "actions", "events", "states"} <= set(category)

    action_ids = {a["id"] for a in category["actions"]}
    assert action_ids == {tp.A_SCENE, tp.A_SOURCE, tp.A_MUTE, tp.A_STREAM, tp.A_RECORD, tp.A_REPLAY,
                          tp.A_CHAT, tp.A_SB_ACTION, tp.A_MARK}
    for action in category["actions"]:
        assert action["type"] == "communicate"
        line = action["lines"]["action"][0]
        assert line["language"] == "default"
        placeholders = set(re.findall(r"\{\$(.+?)\$\}", line["data"][0]["lineFormat"]))
        assert placeholders == {d["id"] for d in action["data"]}, action["id"]
        for d in action["data"]:
            assert d["type"] in ("text", "choice") and "default" in d
            if d["type"] == "choice":
                assert isinstance(d["valueChoices"], list)

    state_ids = [s["id"] for s in category["states"]]
    assert len(state_ids) == len(set(state_ids))
    for s in category["states"]:
        assert {"id", "type", "desc", "default"} <= set(s)
        if s["type"] == "choice":
            assert s["default"] in s["valueChoices"]
    for name in ("twitch", "streamerbot", "obs", "youtube", "transcription"):
        assert tp.health_state_id(name) in state_ids

    for e in category["events"]:
        assert e["type"] == "communicate" and e["valueStateId"] in state_ids
        assert all(ls["id"].startswith(e["id"] + ".") for ls in e["localstates"])
    assert {e["id"] for e in category["events"]} == {tp.E_RAID, tp.E_GIFT_BOMB, tp.E_SUPERCHAT,
                                                      tp.E_WENT_LIVE, tp.E_WENT_OFFLINE, tp.E_AUTOMATION}
    assert entry["settings"][0]["name"] == tp.STATUS_SETTING and entry["settings"][0]["readOnly"]


async def test_every_action_has_a_handler(env: Env):
    handlers = env.hub.touchportal._actions()
    assert set(handlers) == {a["id"] for a in tp.actions()}


def test_tpp_is_a_zip_with_one_plugin_folder():
    zf = zipfile.ZipFile(io.BytesIO(tp.build_tpp()))
    assert sorted(zf.namelist()) == ["StreamHub/entry.tp", "StreamHub/icon.png"]
    assert json.loads(zf.read("StreamHub/entry.tp")) == tp.build_entry()
    assert zf.read("StreamHub/icon.png").startswith(b"\x89PNG\r\n\x1a\n")
    assert " " not in tp.PLUGIN_FOLDER


async def test_tpp_download(env: Env):
    r = await env.api.get("/api/touchportal/plugin.tpp")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert 'filename="StreamHub.tpp"' in r.headers["content-disposition"]
    assert "StreamHub/entry.tp" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert (await env.api.get("/api/touchportal/entry.tp")).json()["id"] == "stream_hub"


# ----- connection -----------------------------------------------------------------


async def test_off_by_default(env: Env):
    await until(lambda: env.status()["state"] == "disabled")
    assert "Turned off" in env.status()["detail"]
    assert env.tp.connections == 0


async def test_pairs_and_publishes_states(env: Env):
    await publish(env.hub, EventKind.FOLLOW, "earlyfan")  # before Touch Portal connects
    await publish(env.hub, EventKind.RAID, "bigraider", viewers=42)
    await env.enable()
    assert env.tp.received[0] == {"type": "pair", "id": "stream_hub"}
    assert env.status()["detail"] == "Connected to Touch Portal 4.4.0"

    states = env.tp.states()
    # Restored from the database.
    assert states[tp.S_LAST_FOLLOWER] == "earlyfan"
    assert states[tp.S_LAST_RAIDER] == "bigraider" and states[tp.S_LAST_RAID_VIEWERS] == "42"
    assert states[tp.S_LAST_SUBSCRIBER] == ""
    assert states[tp.S_SESSION_FOLLOWS] == "0"  # not live, so no session
    assert states[tp.S_TWITCH_LIVE] == "Offline" and states[tp.S_YOUTUBE_LIVE] == "Offline"
    assert states[tp.S_MIC_MUTED] == "Unknown" and states[tp.S_OBS_SCENE] == ""
    assert states[tp.health_state_id("twitch")] in ("disabled", "error", "disconnected")
    assert states[tp.health_state_id("youtube")] in ("disabled", "error", "disconnected")
    assert states[tp.S_LAST_ERROR] == ""
    setting = env.tp.of_type("settingUpdate")[0]
    assert setting["name"] == tp.STATUS_SETTING and "Connected to Stream Hub" in setting["value"]

    info = (await env.api.get("/api/touchportal")).json()
    assert info["connected"] and info["touchportal_version"] == "4.4.0" and info["status"]["state"] == "connected"


async def test_states_follow_events_and_sessions(env: Env):
    await env.enable()
    hub = env.hub
    await publish(hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=True)
    await until(lambda: env.tp.states().get(tp.S_TWITCH_LIVE) == "Live" and env.tp.triggers(tp.E_WENT_LIVE) != [])
    [went] = env.tp.triggers(tp.E_WENT_LIVE)
    assert went["states"] == {f"{tp.E_WENT_LIVE}.platform": "Twitch"}

    await publish(hub, EventKind.FOLLOW, "newfan")
    await publish(hub, EventKind.SUBSCRIBE, "subber", tier="1000")
    await publish(hub, EventKind.RESUB, "loyal", months=3)
    await publish(hub, EventKind.GIFT_SUBS, "generous", count=5)
    await publish(hub, EventKind.MEMBER, "ytfan", platform=Platform.YOUTUBE)
    await publish(hub, EventKind.GIFT_MEMBERS, "ytgen", platform=Platform.YOUTUBE, count=3)
    await until(lambda: env.tp.states().get(tp.S_SESSION_MEMBERS) == "4" and env.tp.triggers(tp.E_GIFT_BOMB) != [])
    states = env.tp.states()
    assert states[tp.S_LAST_FOLLOWER] == "newfan"
    assert states[tp.S_LAST_SUBSCRIBER] == "generous"
    assert states[tp.S_SESSION_FOLLOWS] == "1"
    assert states[tp.S_SESSION_SUBS] == "7"  # 1 new + 1 resub + 5 gifted

    # Gift bombs at or above the threshold (default 5) fire the event.
    bombs = env.tp.triggers(tp.E_GIFT_BOMB)
    assert [b["states"][f"{tp.E_GIFT_BOMB}.gifter"] for b in bombs] == ["generous"]
    assert bombs[0]["states"][f"{tp.E_GIFT_BOMB}.count"] == "5"

    # A connector confirming it's still live doesn't fire "went live" again.
    await publish(hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=True)
    await publish(hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=False)
    await until(lambda: len(env.tp.triggers(tp.E_WENT_OFFLINE)) == 1)
    assert env.tp.states()[tp.S_TWITCH_LIVE] == "Offline"
    assert len(env.tp.triggers(tp.E_WENT_LIVE)) == 1
    assert len(env.tp.triggers(tp.E_WENT_OFFLINE)) == 1
    await until(lambda: env.tp.states().get(tp.S_SESSION_FOLLOWS) == "0")  # session over


async def test_event_thresholds(env: Env):
    await env.enable()
    hub = env.hub
    await hub.settings.update("touchportal", {"raid_min_viewers": 10, "superchat_min_amount": 5})
    await publish(hub, EventKind.RAID, "small", viewers=5)
    await publish(hub, EventKind.RAID, "big", viewers=20)
    await publish(hub, EventKind.SUPERCHAT, "cheap", platform=Platform.YOUTUBE, amount=2, currency="USD",
                  display="$2.00")
    await publish(hub, EventKind.SUPERCHAT, "rich", platform=Platform.YOUTUBE, amount=10, currency="USD",
                  display="$10.00", message="hi")
    await publish(hub, EventKind.GIFT_SUBS, "tiny", count=2)
    await until(lambda: len(env.tp.triggers(tp.E_SUPERCHAT)) == 1)
    [raid] = env.tp.triggers(tp.E_RAID)
    assert raid["states"] == {f"{tp.E_RAID}.raider": "big", f"{tp.E_RAID}.viewers": "20",
                              f"{tp.E_RAID}.platform": "Twitch"}
    [sc] = env.tp.triggers(tp.E_SUPERCHAT)
    assert sc["states"][f"{tp.E_SUPERCHAT}.user"] == "rich"
    assert sc["states"][f"{tp.E_SUPERCHAT}.display"] == "$10.00"
    assert sc["states"][f"{tp.E_SUPERCHAT}.message"] == "hi"
    assert env.tp.triggers(tp.E_GIFT_BOMB) == []
    assert all(isinstance(v, str) for m in env.tp.triggers() for v in m["states"].values())


async def test_unpublished_states_are_not_sent(env: Env):
    await env.hub.settings.update("touchportal", {"publish_health": False})
    await env.enable()
    assert not any(k.startswith("stream_hub.health") for k in env.tp.states())
    await env.hub.settings.update("touchportal", {"publish_health": True})
    await until(lambda: tp.S_HEALTH_SUMMARY in env.tp.states())


async def test_waits_quietly_until_touch_portal_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    fake = FakeTouchPortal()
    monkeypatch.setenv("STREAM_HUB_TOUCHPORTAL_ADDR", f"127.0.0.1:{port}")
    bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
    app = create_app(bootstrap, secrets=MemorySecretStore())
    hub: Hub = app.state.hub
    await hub.start()
    try:
        await hub.settings.update("touchportal", {"enabled": True, "reconnect_seconds": 2})

        def status() -> dict[str, Any]:
            return next(s for s in hub.status.snapshot() if s["name"] == "touchportal")

        await until(lambda: "isn't running" in (status()["detail"] or ""))
        assert status()["state"] == "disconnected"
        await fake.start(port)
        await until(lambda: status()["state"] == "connected", timeout=6)

        # Touch Portal quitting: back to waiting, then reconnects when it's back.
        await fake.close()
        await until(lambda: status()["state"] != "connected")
        await fake.start(port)
        await until(lambda: status()["state"] == "connected", timeout=8)
        assert fake.connections == 2
    finally:
        await hub.stop()
        await fake.close()


async def test_no_answer_to_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tp_connector, "HANDSHAKE_TIMEOUT_SECONDS", 0.2)
    async with make_env(tmp_path, monkeypatch, fake=FakeTouchPortal(answer_pair=False)) as env:
        await env.hub.settings.update("touchportal", {"enabled": True})
        await until(lambda: "plugin imported" in (env.status()["detail"] or ""))
        assert env.status()["state"] == "disconnected"


async def test_old_touch_portal_and_plugin_are_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with make_env(tmp_path, monkeypatch, fake=FakeTouchPortal(sdk_version=6, plugin_version=0)) as env:
        await env.enable()
        detail = env.status()["detail"]
        assert "older than 10" in detail and "out of date" in detail


async def test_close_plugin_stops_until_reconnect(env: Env):
    await env.enable()
    await env.tp.send({"type": "closePlugin", "pluginId": "stream_hub"})
    await until(lambda: env.status()["state"] == "disabled")
    assert "stopped the plugin" in env.status()["detail"]
    await asyncio.sleep(1.2)  # longer than the first retry would take
    assert env.tp.connections == 1 and env.hub.touchportal.paused

    r = await env.api.post("/api/touchportal/reconnect")
    assert r.status_code == 200
    await env.connected()
    assert env.tp.connections == 2 and not env.hub.touchportal.paused


async def test_ignores_other_messages(env: Env):
    await env.enable()
    await env.tp.send({"type": "broadcast", "event": "pageChange", "pageName": "Main"})
    await env.tp.send({"type": "settings", "values": [{"Stream Hub status": "edited"}]})
    await env.tp.send({"type": "up", "pluginId": "stream_hub", "actionId": tp.A_MARK, "data": []})
    await env.tp.send({"type": "somethingNew"})
    await until(lambda: env.hub.touchportal.tp_settings.get("Stream Hub status") == "edited")
    assert env.status()["state"] == "connected"


async def test_stop_is_prompt_while_connected(env: Env):
    await env.enable()
    started = time.monotonic()
    await env.hub.touchportal.stop()
    assert time.monotonic() - started < 1.5
    assert not env.hub.touchportal.is_connected


# ----- actions -------------------------------------------------------------------


async def test_obs_actions_and_lists(full_env: Env):
    env = full_env
    assert env.obs is not None
    await until(lambda: tp.D_SCENE in env.tp.choices())
    choices = env.tp.choices()
    assert choices[tp.D_SCENE] == ["Starting", "Game", "Ending"]
    assert choices[tp.D_SOURCE_SCENE][0] == tp.CURRENT_SCENE
    assert "Webcam" in choices[tp.D_SOURCE_NAME] and "Countdown" in choices[tp.D_SOURCE_NAME]
    assert choices[tp.D_MUTE_INPUT][0] == tp.MICROPHONE and "Mic/Aux" in choices[tp.D_MUTE_INPUT]
    assert env.tp.states()[tp.S_OBS_SCENE] == "Starting"
    assert env.tp.states()[tp.S_MIC_MUTED] == "Unmuted"

    await env.tp.action(tp.A_SCENE, {tp.D_SCENE: "game"})
    await until(lambda: env.tp.states().get(tp.S_OBS_SCENE) == "Game")
    assert ("SetCurrentProgramScene", {"sceneName": "Game"}) in env.obs.requests

    await env.tp.action(tp.A_MUTE, {tp.D_MUTE_MODE: "Toggle", tp.D_MUTE_INPUT: tp.MICROPHONE})
    await until(lambda: env.tp.states().get(tp.S_MIC_MUTED) == "Muted")

    await env.tp.action(tp.A_SOURCE, {tp.D_SOURCE_MODE: "Hide", tp.D_SOURCE_NAME: "Webcam",
                                      tp.D_SOURCE_SCENE: tp.CURRENT_SCENE})
    await until(lambda: any(r[0] == "SetSceneItemEnabled" for r in env.obs.requests))
    assert ("SetSceneItemEnabled", {"sceneName": "Game", "sceneItemId": 2, "sceneItemEnabled": False}) in env.obs.requests

    await env.tp.action(tp.A_STREAM, {tp.D_STREAM_MODE: "Start"})
    await until(lambda: env.tp.states().get(tp.S_OBS_STREAMING) == "On")
    await env.tp.action(tp.A_RECORD, {tp.D_RECORD_MODE: "Toggle"})
    await until(lambda: env.tp.states().get(tp.S_OBS_RECORDING) == "On")
    await env.tp.action(tp.A_REPLAY, kind="down")  # a hold press works like a tap
    await until(lambda: any(r[0] == "SaveReplayBuffer" for r in env.obs.requests))
    assert env.tp.states()[tp.S_LAST_ERROR] == ""

    # Picking a scene in the source action narrows that button's source list.
    await env.tp.send({"type": "listChange", "pluginId": "stream_hub", "actionId": tp.A_SOURCE,
                       "listId": tp.D_SOURCE_SCENE, "instanceId": "btn-1", "value": "Starting"})
    await until(lambda: any(m.get("instanceId") == "btn-1" for m in env.tp.of_type("choiceUpdate")))
    narrowed = next(m for m in env.tp.of_type("choiceUpdate") if m.get("instanceId") == "btn-1")
    assert narrowed == {"type": "choiceUpdate", "id": tp.D_SOURCE_NAME, "instanceId": "btn-1", "value": ["Countdown"]}


async def test_failed_action_sets_last_error(full_env: Env):
    env = full_env
    await env.tp.action(tp.A_SCENE, {tp.D_SCENE: "Nope"})
    await until(lambda: env.tp.states().get(tp.S_LAST_ERROR) == 'OBS has no scene named "Nope"')
    await env.tp.action(tp.A_SOURCE, {tp.D_SOURCE_MODE: "Toggle", tp.D_SOURCE_NAME: ""})
    await until(lambda: env.tp.states().get(tp.S_LAST_ERROR) == "Pick the source to show or hide")
    await env.tp.action("stream_hub.not_a_thing")
    await until(lambda: "Unknown action" in env.tp.states().get(tp.S_LAST_ERROR, ""))
    await env.tp.action(tp.A_SCENE, {tp.D_SCENE: "Game"})
    await until(lambda: env.tp.states().get(tp.S_LAST_ERROR) == "")
    assert env.status()["state"] == "connected"


async def test_obs_not_connected(env: Env):
    await env.enable()
    await env.tp.action(tp.A_STREAM, {tp.D_STREAM_MODE: "Stop"})
    await until(lambda: env.tp.states().get(tp.S_LAST_ERROR) == "OBS isn't connected")


async def test_streamerbot_actions(full_env: Env):
    env = full_env
    assert env.sb is not None
    await until(lambda: tp.D_SB_ACTION in env.tp.choices())
    assert env.tp.choices()[tp.D_SB_ACTION] == ["Hub: Send Chat", "Shoutout"]

    await env.tp.action(tp.A_CHAT, {tp.D_CHAT_TEXT: "  brb  in 5 ", tp.D_CHAT_TARGET: "Twitch"})
    await until(lambda: len(env.sb.did) == 1)
    assert env.sb.did[0] == {"action": {"id": "a-1"}, "args": {"message": "brb in 5", "platform": "twitch"}}

    await env.tp.action(tp.A_SB_ACTION, {tp.D_SB_ACTION: "shoutout", tp.D_SB_INPUT: "friend"})
    await until(lambda: len(env.sb.did) == 2)
    assert env.sb.did[1] == {"action": {"id": "a-2"}, "args": {"source": "touchportal", "input": "friend"}}

    # New actions show up in the dropdown once Streamer.bot's list is reloaded.
    env.sb.actions.append({"id": "a-3", "name": "Clip it", "group": "", "enabled": True})
    r = await env.api.post("/api/streamerbot/refresh")
    assert r.status_code == 200
    await until(lambda: env.tp.choices()[tp.D_SB_ACTION][-1] == "Clip it")

    await env.tp.action(tp.A_CHAT, {tp.D_CHAT_TEXT: "   ", tp.D_CHAT_TARGET: "Twitch"})
    await until(lambda: env.tp.states().get(tp.S_LAST_ERROR) == "Type a message first")
    assert len(env.sb.did) == 2


async def test_mark_timestamp(full_env: Env):
    env = full_env
    await env.tp.action(tp.A_MARK, {tp.D_MARK_LABEL: "  big   play "})
    feed: list[dict[str, Any]] = []

    async def markers() -> list[dict[str, Any]]:
        return [i for i in (await env.api.get("/api/feed")).json() if i["kind"] == "marker"]

    async with asyncio.timeout(3):
        while not feed:
            feed = await markers()
            await asyncio.sleep(0.02)
    assert feed[0]["payload"] == {"label": "big play", "source": "touchportal"}
    assert feed[0]["platform"] == "hub"


# ----- REST fallback ------------------------------------------------------------------


async def test_rest_marker_and_action(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with make_env(tmp_path, monkeypatch, with_sb=True) as env:
        assert env.sb is not None
        await until(lambda: env.hub.streamerbot.is_connected)
        await publish(env.hub, EventKind.STREAM_STATE, platform=Platform.TWITCH, live=True)

        r = await env.api.post("/api/markers", json={"label": "Boss down"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] and body["label"] == "Boss down" and body["session_id"] == env.hub.sessions.session_id
        r = await env.api.post("/api/markers")  # no body: an unlabeled marker
        assert r.status_code == 200 and r.json()["label"] == ""
        feed = (await env.api.get(f"/api/feed?session_id={env.hub.sessions.session_id}")).json()
        assert [i["payload"]["label"] for i in feed if i["kind"] == "marker"] == ["Boss down", ""]
        assert (await env.api.post("/api/markers", json={"label": "x" * 201})).status_code == 422

        r = await env.api.post("/api/streamerbot/action", json={"action": "Shoutout", "args": {"user": "pal"}})
        assert r.status_code == 200 and r.json() == {"ok": True, "action": "Shoutout", "id": "a-2"}
        assert env.sb.did[-1] == {"action": {"id": "a-2"}, "args": {"user": "pal"}}
        r = await env.api.post("/api/streamerbot/action", json={"id": "a-1"})
        assert r.status_code == 200 and r.json()["action"] == "Hub: Send Chat"
        r = await env.api.post("/api/streamerbot/action", json={"action": "Missing"})
        assert r.status_code == 404 and "Missing" in r.json()["detail"]
        assert (await env.api.post("/api/streamerbot/action", json={})).status_code == 422

        env.sb.actions[1]["enabled"] = False
        await env.hub.streamerbot.refresh_actions()
        r = await env.api.post("/api/streamerbot/action", json={"action": "Shoutout"})
        assert r.status_code == 409


async def test_rest_action_without_streamerbot(env: Env):
    r = await env.api.post("/api/streamerbot/action", json={"action": "Shoutout"})
    assert r.status_code == 503


async def test_rest_commands_keep_lan_rules(env: Env):
    """A LAN device can't use the new endpoints unless LAN access is on and it has the token."""
    transport = httpx.ASGITransport(app=env.api._transport.app, client=("192.168.1.50", 50000))  # type: ignore[attr-defined]
    async with httpx.AsyncClient(transport=transport, base_url="http://192.168.1.10:3000") as lan:
        assert (await lan.post("/api/markers", json={"label": "x"})).status_code in (400, 403)
        assert (await lan.post("/api/streamerbot/action", json={"action": "x"})).status_code in (400, 403)
        assert (await lan.get("/api/touchportal/plugin.tpp")).status_code in (400, 403)
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as lan:
        assert (await lan.post("/api/markers", json={"label": "x"})).status_code == 403
