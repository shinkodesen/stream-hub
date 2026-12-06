import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_twitch_eventsub import until
from websockets.asyncio.server import ServerConnection, serve

from conftest import BASE_URL
from stream_hub.app import Hub, create_app
from stream_hub.config import Bootstrap
from stream_hub.connectors.streamerbot import auth_response
from stream_hub.models import EventKind, HubEvent, Platform
from stream_hub.secret_store import MemorySecretStore


class FakeStreamerbot:
    def __init__(self, password: str | None = None) -> None:
        self.password = password
        self.actions = [
            {"id": "a-1", "name": "Hub: Send Chat", "group": "Hub", "enabled": True, "subaction_count": 2},
            {"id": "a-2", "name": "Shoutout", "group": "", "enabled": True, "subaction_count": 1},
        ]
        self.did: list[dict[str, Any]] = []
        self.requests: list[str] = []

    async def handler(self, ws: ServerConnection) -> None:
        hello: dict[str, Any] = {"request": "Hello", "info": {"name": "Streamer.bot", "version": "0.2.6"}}
        if self.password:
            hello["authentication"] = {"challenge": "chal", "salt": "salty"}
        await ws.send(json.dumps(hello))
        authed = not self.password
        async for raw in ws:
            msg = json.loads(raw)
            self.requests.append(msg["request"])
            reply: dict[str, Any] = {"id": msg["id"], "status": "ok"}
            if msg["request"] == "Authenticate":
                if msg["authentication"] != auth_response(self.password or "", "salty", "chal"):
                    await ws.send(json.dumps({"id": msg["id"], "status": "error", "error": "Authentication failed"}))
                    await ws.close()
                    return
                authed = True
            elif not authed:
                reply = {"id": msg["id"], "status": "error", "error": "Not authenticated"}
            elif msg["request"] == "GetActions":
                reply.update(actions=self.actions, count=len(self.actions))
            elif msg["request"] == "DoAction":
                self.did.append({"action": msg["action"], "args": msg["args"]})
            await ws.send(json.dumps(reply))


class Env:
    def __init__(self, hub: Hub, sb: FakeStreamerbot, api: httpx.AsyncClient, secrets: MemorySecretStore) -> None:
        self.hub, self.sb, self.api, self.secrets = hub, sb, api, secrets

    def status(self) -> dict[str, Any]:
        return next(s for s in self.hub.status.snapshot() if s["name"] == "streamerbot")


async def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str | None,
                   stored_password: str | None) -> AsyncIterator[Env]:
    sb = FakeStreamerbot(password)
    async with serve(sb.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("STREAM_HUB_STREAMERBOT_URL", f"ws://127.0.0.1:{port}/")
        secrets = MemorySecretStore()
        if stored_password:
            secrets.set("streamerbot_password", stored_password)
        bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
        app = create_app(bootstrap, secrets=secrets)
        hub: Hub = app.state.hub
        await hub.start()
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as api:
            try:
                yield Env(hub, sb, api, secrets)
            finally:
                await hub.stop()


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async for e in make_env(tmp_path, monkeypatch, None, None):
        yield e


@pytest.fixture
async def auth_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    async for e in make_env(tmp_path, monkeypatch, "hunter2", None):
        yield e


def test_auth_response_matches_streamerbot_docs():
    # secret = b64(sha256(password + salt)); auth = b64(sha256(secret + challenge))
    import base64
    import hashlib

    secret = base64.b64encode(hashlib.sha256(b"pwsalt").digest()).decode()
    expected = base64.b64encode(hashlib.sha256((secret + "chal").encode()).digest()).decode()
    assert auth_response("pw", "salt", "chal") == expected


async def test_connects_and_lists_actions(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    assert env.status()["detail"] == "Connected to Streamer.bot 0.2.6"
    info = (await env.api.get("/api/streamerbot")).json()
    assert info["connected"] and info["send_action_found"]
    assert [a["name"] for a in info["actions"]] == ["Hub: Send Chat", "Shoutout"]


async def test_send_chat_runs_action_per_platform(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    r = await env.api.post("/api/chat/send", json={"message": "  thanks   for the raid! ", "target": "twitch"})
    assert r.status_code == 200 and r.json()["platforms"] == ["twitch"]
    assert env.sb.did == [{"action": {"id": "a-1"}, "args": {"message": "thanks for the raid!", "platform": "twitch"}}]

    # "live" goes to every live platform.
    for p in (Platform.TWITCH, Platform.YOUTUBE):
        await env.hub.bus.publish(HubEvent(platform=p, kind=EventKind.STREAM_STATE, payload={"live": True}))
    r = await env.api.post("/api/chat/send", json={"message": "hi all"})
    assert r.json()["platforms"] == ["twitch", "youtube"]
    assert [d["args"]["platform"] for d in env.sb.did[1:]] == ["twitch", "youtube"]


async def test_live_target_when_offline_uses_twitch(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    r = await env.api.post("/api/chat/send", json={"message": "hi", "target": "live"})
    assert r.json()["platforms"] == ["twitch"]
    await env.hub.settings.update("platforms", {"twitch_enabled": False})
    r = await env.api.post("/api/chat/send", json={"message": "hi", "target": "live"})
    assert r.status_code == 409


async def test_send_validation(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    assert (await env.api.post("/api/chat/send", json={"message": "   "})).status_code == 422
    assert (await env.api.post("/api/chat/send", json={"message": "x" * 501})).status_code == 422
    assert env.sb.did == []


async def test_missing_action(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.hub.settings.update("streamerbot", {"send_action": "Nope"})  # restarts the connector
    await until(lambda: "No action named" in (env.status()["detail"] or ""))
    r = await env.api.post("/api/chat/send", json={"message": "hi", "target": "twitch"})
    assert r.status_code == 502 and "Nope" in r.json()["detail"]

    env.sb.actions.append({"id": "a-3", "name": "nope", "group": "", "enabled": True})
    r = await env.api.post("/api/chat/send", json={"message": "hi", "target": "twitch"})
    assert r.status_code == 200 and env.sb.did[-1]["action"] == {"id": "a-3"}
    assert env.status()["detail"] == "Connected to Streamer.bot 0.2.6"


async def test_not_connected(tmp_path: Path, secrets: MemorySecretStore):
    bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
    app = create_app(bootstrap, secrets=secrets)  # conftest points it at a closed port
    hub: Hub = app.state.hub
    await hub.start()
    try:
        await until(lambda: next(s for s in hub.status.snapshot() if s["name"] == "streamerbot")["state"] == "disconnected")
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as api:
            r = await api.post("/api/chat/send", json={"message": "hi"})
            assert r.status_code == 503
    finally:
        await hub.stop()


async def test_password_required(auth_env: Env):
    await until(lambda: auth_env.status()["state"] == "error")
    assert "asks for a password" in auth_env.status()["detail"]

    # Saving the password reconnects.
    r = await auth_env.api.put("/api/secrets/streamerbot_password", json={"value": "hunter2"})
    assert r.status_code == 200
    await until(lambda: auth_env.status()["state"] == "connected")
    assert auth_env.sb.requests[:2] == ["Authenticate", "GetActions"]


async def test_wrong_password(auth_env: Env):
    await until(lambda: auth_env.status()["state"] == "error")
    await auth_env.api.put("/api/secrets/streamerbot_password", json={"value": "wrong"})
    await until(lambda: "rejected the password" in (auth_env.status()["detail"] or ""))
    assert auth_env.status()["state"] == "error"
