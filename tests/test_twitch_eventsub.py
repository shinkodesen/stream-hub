import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from twitch_fake import CLIENT_ID, CLIENT_SECRET, USER_ID, FakeTwitch
from websockets.asyncio.server import ServerConnection, serve

from stream_hub import twitch as twitch_pkg
from stream_hub.app import Hub
from stream_hub.config import Bootstrap
from stream_hub.models import EventKind, HubEvent, Platform
from stream_hub.secret_store import MemorySecretStore
from stream_hub.twitch import eventsub


class FakeEventSub:
    """A fake eventsub.wss.twitch.tv."""

    def __init__(self, keepalive: int = 10) -> None:
        self.keepalive = keepalive
        self.connections: list[ServerConnection] = []
        self.url = ""
        self.sent = 0

    async def handler(self, ws: ServerConnection) -> None:
        self.connections.append(ws)
        session_id = f"session-{len(self.connections)}"
        await ws.send(json.dumps({
            "metadata": {"message_id": f"welcome-{session_id}", "message_type": "session_welcome"},
            "payload": {"session": {"id": session_id, "keepalive_timeout_seconds": self.keepalive}},
        }))
        await ws.wait_closed()

    async def notify(self, sub_type: str, event: dict[str, Any], message_id: str | None = None,
                     ts: str = "2026-12-06T19:00:00.123456789Z") -> None:
        self.sent += 1
        await self.connections[-1].send(json.dumps({
            "metadata": {"message_id": message_id or f"msg-{self.sent}", "message_type": "notification",
                         "message_timestamp": ts, "subscription_type": sub_type},
            "payload": {"subscription": {"type": sub_type}, "event": event},
        }))

    async def send(self, message: dict[str, Any]) -> None:
        await self.connections[-1].send(json.dumps(message))


async def until(cond: Callable[[], bool], timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


class Env:
    def __init__(self, hub: Hub, twitch: FakeTwitch, server: FakeEventSub) -> None:
        self.hub, self.twitch, self.server = hub, twitch, server
        self.events: list[HubEvent] = []

    def status(self) -> dict[str, Any]:
        return next(s for s in self.hub.status.snapshot() if s["name"] == "twitch")

    def of(self, kind: EventKind) -> list[HubEvent]:
        return [e for e in self.events if e.kind == kind]


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    server = FakeEventSub()
    twitch = FakeTwitch()
    async with serve(server.handler, "127.0.0.1", 0) as ws_server:
        port = ws_server.sockets[0].getsockname()[1]
        server.url = f"ws://127.0.0.1:{port}"
        monkeypatch.setenv("STREAM_HUB_TWITCH_EVENTSUB_URL", server.url)

        secrets = MemorySecretStore()
        secrets.set("twitch_client_secret", CLIENT_SECRET)
        tokens = twitch.issue()
        secrets.set("twitch_tokens", json.dumps({
            "access_token": tokens["access_token"], "refresh_token": tokens["refresh_token"],
            "user_id": USER_ID, "login": "streamer", "display_name": "Streamer", "scopes": tokens["scope"],
        }))
        bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
        hub = Hub(bootstrap, secrets=secrets, http_transport=twitch.transport())
        e = Env(hub, twitch, server)
        hub.bus.on_event(lambda ev: _append(e.events, ev))
        await hub.start()
        await hub.settings.update("chat", {"bot_names": "StreamBot"})
        await hub.settings.update("accounts", {"twitch_client_id": CLIENT_ID})  # restarts the connector
        try:
            yield e
        finally:
            await hub.stop()


async def _append(events: list[HubEvent], ev: HubEvent) -> None:
    events.append(ev)


async def test_connects_and_subscribes(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    assert env.status()["detail"] == "Connected as Streamer"
    types = {s["type"] for s in env.twitch.subscriptions}
    assert {"channel.chat.message", "channel.follow", "channel.raid", "stream.online"} <= types
    notices = next(s for s in env.twitch.subscriptions if s["type"] == "channel.chat.notification")
    assert notices["condition"] == {"broadcaster_user_id": USER_ID, "user_id": USER_ID}
    assert all(s["transport"] == {"method": "websocket", "session_id": "session-1"} for s in env.twitch.subscriptions)
    chat = next(s for s in env.twitch.subscriptions if s["type"] == "channel.chat.message")
    assert chat["condition"] == {"broadcaster_user_id": USER_ID, "user_id": USER_ID}


CHAT = {
    "broadcaster_user_id": USER_ID, "chatter_user_id": "42", "chatter_user_login": "pixelpaws",
    "chatter_user_name": "PixelPaws", "message_id": "abc-123", "color": "#9B8CFF",
    "badges": [{"set_id": "subscriber", "id": "12", "info": "12"}],
    "message": {"text": "hello Kappa", "fragments": [
        {"type": "text", "text": "hello ", "cheermote": None, "emote": None, "mention": None},
        {"type": "emote", "text": "Kappa", "cheermote": None, "mention": None,
         "emote": {"id": "25", "emote_set_id": "0", "owner_id": "0", "format": ["static"]}},
    ]},
}


async def test_chat_message(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.server.notify("channel.chat.message", CHAT)
    await until(lambda: bool(env.of(EventKind.CHAT)))
    e = env.of(EventKind.CHAT)[0]
    assert e.id == "twitch-chat-abc-123" and e.platform == Platform.TWITCH
    assert e.user is not None and e.user.display_name == "PixelPaws" and e.user.badges == ["subscriber"]
    assert e.user.color == "#9B8CFF" and not e.user.is_bot
    assert e.payload["text"] == "hello Kappa"
    assert e.payload["fragments"][1] == {
        "type": "emote", "text": "Kappa", "id": "25",
        "url": "https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/1.0",
    }
    assert e.ts.isoformat().startswith("2026-12-06T19:00:00.123456")
    feed = await env.hub.db.feed(limit=10)
    assert any(row["id"] == "twitch-chat-abc-123" for row in feed)


async def test_bot_names_and_redelivery(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    bot = {**CHAT, "chatter_user_login": "streambot", "chatter_user_name": "StreamBot", "message_id": "b1",
           "message": {"text": "Welcome!", "fragments": [{"type": "text", "text": "Welcome!"}]}}
    await env.server.notify("channel.chat.message", bot, message_id="same")
    await env.server.notify("channel.chat.message", {**bot, "message_id": "b2"}, message_id="same")
    await env.server.notify("channel.follow", {"user_id": "7", "user_login": "fan", "user_name": "Fan",
                                               "followed_at": "2026-12-06T19:01:00Z"})
    await until(lambda: bool(env.of(EventKind.FOLLOW)))
    chats = env.of(EventKind.CHAT)
    assert len(chats) == 1 and chats[0].user is not None and chats[0].user.is_bot
    assert "fragments" not in chats[0].payload


async def test_event_mapping(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    user = {"user_id": "7", "user_login": "fan", "user_name": "Fan"}
    await env.server.notify("channel.subscribe", {**user, "tier": "1000", "is_gift": True})
    await env.server.notify("channel.subscribe", {**user, "tier": "2000", "is_gift": False})
    await env.server.notify("channel.subscription.message", {
        **user, "tier": "1000", "cumulative_months": 14, "streak_months": None, "message": {"text": "still here"}})
    await env.server.notify("channel.subscription.gift", {
        "user_id": None, "user_login": None, "user_name": None, "total": 10, "tier": "1000", "is_anonymous": True})
    await env.server.notify("channel.cheer", {**user, "bits": 500, "message": "Cheer500 gg", "is_anonymous": False})
    await env.server.notify("channel.raid", {
        "from_broadcaster_user_id": "9", "from_broadcaster_user_login": "friend",
        "from_broadcaster_user_name": "Friend", "viewers": 42})
    await env.server.notify("channel.channel_points_custom_reward_redemption.add", {
        **user, "id": "r1", "user_input": "lofi", "reward": {"title": "Pick a song", "cost": 500},
        "redeemed_at": "2026-12-06T19:02:00Z"})
    await until(lambda: bool(env.of(EventKind.REDEMPTION)))

    subs = env.of(EventKind.SUBSCRIBE)
    assert len(subs) == 1 and subs[0].payload == {"tier": "2000", "gifted": False}
    assert env.of(EventKind.RESUB)[0].payload["months"] == 14
    gift = env.of(EventKind.GIFT_SUBS)[0]
    assert gift.payload["count"] == 10 and gift.payload["anonymous"] and gift.user.display_name == "Anonymous"
    assert env.of(EventKind.CHEER)[0].payload["bits"] == 500
    raid = env.of(EventKind.RAID)[0]
    assert raid.user.display_name == "Friend" and raid.payload == {"viewers": 42}
    assert env.of(EventKind.REDEMPTION)[0].payload == {"reward": "Pick a song", "cost": 500, "input": "lofi"}


async def test_subscribes_to_chat_removals(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    by_type = {s["type"]: s for s in env.twitch.subscriptions}
    for sub_type in ("channel.chat.message_delete", "channel.chat.clear_user_messages", "channel.chat.clear"):
        assert by_type[sub_type]["version"] == "1"
        assert by_type[sub_type]["condition"] == {"broadcaster_user_id": USER_ID, "user_id": USER_ID}


async def test_chat_removals(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    channel = {"broadcaster_user_id": USER_ID, "broadcaster_user_login": "streamer", "broadcaster_user_name": "Streamer"}
    target = {"target_user_id": "42", "target_user_login": "pixelpaws", "target_user_name": "PixelPaws"}
    await env.server.notify("channel.chat.message_delete", {**channel, **target, "message_id": "abc-123"})
    await env.server.notify("channel.chat.clear_user_messages", {**channel, **target})
    await env.server.notify("channel.chat.clear", channel)
    await until(lambda: len(env.of(EventKind.CHAT_DELETE)) + len(env.of(EventKind.CHAT_CLEAR)) == 3)

    delete = env.of(EventKind.CHAT_DELETE)[0]
    # message_id is the hub id of the chat message, so consumers match it directly.
    assert delete.payload == {"message_id": "twitch-chat-abc-123"}
    assert delete.user is not None and delete.user.id == "42"
    user_clear, full_clear = env.of(EventKind.CHAT_CLEAR)
    assert user_clear.payload == {"user_id": "42"} and user_clear.user.display_name == "PixelPaws"
    assert full_clear.payload == {} and full_clear.user is None
    # Removals are live only: nothing is stored.
    assert not [r for r in await env.hub.db.feed(limit=50) if r["kind"] in ("chat_delete", "chat_clear")]


async def test_chat_badge_versions_and_highlights(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.server.notify("channel.chat.message", {
        **CHAT, "message_id": "hl-1", "message_type": "channel_points_highlighted",
        "badges": [{"set_id": "subscriber", "id": "12", "info": "14"}, {"set_id": "moderator", "id": "1", "info": ""}],
    })
    await until(lambda: bool(env.of(EventKind.CHAT)))
    e = env.of(EventKind.CHAT)[0]
    assert e.user.badges == ["subscriber", "moderator"]  # unchanged for the dashboard
    assert e.user.badge_ids == ["subscriber/12", "moderator/1"]
    assert e.payload["highlighted"] is True


async def test_badge_images_load_with_channel_badges_winning(env: Env):
    notices: list[dict[str, Any]] = []

    async def on_badges(data: dict[str, Any]) -> None:
        notices.append(data)

    env.hub.bus.on_notice("twitch.badges", on_badges)
    await until(lambda: bool(env.hub.twitch.badges.images))
    images = env.hub.twitch.badges.images
    assert images["subscriber/12"]["url"].endswith("/chan-12/1")  # channel badge beats the global one
    assert images["subscriber/0"]["url2x"].endswith("/global-0/2")
    assert images["moderator/1"]["title"] == "global 1"
    await until(lambda: bool(notices))
    assert notices[-1]["images"] == images


async def test_badge_failure_keeps_previous_images(env: Env):
    await until(lambda: bool(env.hub.twitch.badges.images))
    before = dict(env.hub.twitch.badges.images)
    env.twitch.badges_fail = True
    assert await env.hub.twitch.badges.load(USER_ID) is False
    assert env.hub.twitch.badges.images == before


def notice(notice_type: str, details: dict[str, Any] | None, message: str = "", **extra: Any) -> dict[str, Any]:
    return {
        "chatter_user_id": "7", "chatter_user_login": "fan", "chatter_user_name": "Fan",
        "chatter_is_anonymous": False, "color": "#FF0000", "badges": [], "message_id": f"n-{notice_type}",
        "system_message": f"Fan did {notice_type}", "notice_type": notice_type,
        "message": {"text": message, "fragments": [{"type": "text", "text": message}] if message else []},
        notice_type: details, **extra,
    }


async def test_chat_notices(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.server.notify("channel.chat.notification", notice(
        "watch_streak", {"streak_count": 7, "channel_points_awarded": 450}, "love this stream"))
    await env.server.notify("channel.chat.notification", notice("announcement", {"color": "BLUE"}, "giveaway at 9"))
    await env.server.notify("channel.chat.notification", notice(
        "charity_donation", {"charity_name": "Save the Fish",
                             "amount": {"value": 1050, "decimal_places": 2, "currency": "USD"}}))
    # Subs, gifts and raids already have their own events, so these notices are skipped.
    await env.server.notify("channel.chat.notification", notice("sub", {"sub_tier": "1000"}))
    await env.server.notify("channel.chat.notification", notice("shared_chat_announcement", {"color": ""}))
    await env.server.notify("channel.chat.notification", notice(
        "modiversary", {"months": 1}, chatter_is_anonymous=True, chatter_user_id=None))
    await until(lambda: len(env.of(EventKind.CHAT_NOTICE)) == 4)

    streak, announcement, charity, modiversary = env.of(EventKind.CHAT_NOTICE)
    assert streak.id == "twitch-notice-n-watch_streak" and streak.user.display_name == "Fan"
    assert streak.payload["summary"] == "is on a 7-stream watch streak (+450 points)"
    assert streak.payload["message"] == "love this stream" and streak.payload["details"]["streak_count"] == 7
    assert announcement.payload["summary"] == "made an announcement" and announcement.payload["message"] == "giveaway at 9"
    assert charity.payload["summary"] == "donated 10.50 USD to Save the Fish"
    assert modiversary.user.display_name == "Anonymous" and modiversary.payload["summary"] == "has been a mod for 1 month"
    assert not env.of(EventKind.SUBSCRIBE)


async def test_stream_online_offline_drive_sessions(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.server.notify("stream.online", {"id": "s1", "type": "live", "started_at": "2026-12-06T18:59:00Z"})
    await until(lambda: env.hub.sessions.session_id is not None)
    started = env.hub.sessions.session_started_at
    assert started is not None and started.isoformat() == "2026-12-06T18:59:00+00:00"
    await env.server.notify("stream.offline", {})
    await until(lambda: env.hub.sessions.session_id is None)


async def test_live_on_connect(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    assert env.hub.sessions.session_id is None
    env.twitch.live = {"id": "s9", "type": "live", "started_at": "2026-12-06T18:00:00Z"}
    await env.hub.twitch.restart()
    await until(lambda: env.hub.sessions.session_id is not None)
    assert env.hub.sessions.live[Platform.TWITCH].isoformat() == "2026-12-06T18:00:00+00:00"


async def test_missing_scope_reported(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.twitch.reject_subscriptions = {"channel.cheer"}
    await env.hub.twitch.restart()
    await until(lambda: env.status()["detail"] == "Connected as Streamer. Not receiving: cheers")
    assert env.status()["state"] == "connected"


async def test_chat_rejected_needs_reconnect(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.twitch.reject_subscriptions = {"channel.chat.message"}
    await env.hub.twitch.restart()
    await until(lambda: env.status()["state"] == "error")
    assert "chat access" in env.status()["detail"]


async def test_session_reconnect(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    before = len(env.twitch.subscriptions)
    await env.server.send({
        "metadata": {"message_id": "rc", "message_type": "session_reconnect"},
        "payload": {"session": {"id": "session-1", "reconnect_url": env.server.url}},
    })
    await until(lambda: len(env.server.connections) == 2)
    await until(lambda: env.server.connections[0].state.name == "CLOSED")
    await env.server.notify("channel.chat.message", CHAT)
    await until(lambda: bool(env.of(EventKind.CHAT)))
    assert len(env.twitch.subscriptions) == before  # subscriptions carry over
    assert env.status()["state"] == "connected"


async def test_keepalive_timeout_reconnects(env: Env, monkeypatch: pytest.MonkeyPatch):
    await until(lambda: env.status()["state"] == "connected")
    monkeypatch.setattr(eventsub, "KEEPALIVE_GRACE_SECONDS", 0)
    env.server.keepalive = 0.2  # type: ignore[assignment]
    await env.hub.twitch.restart()
    await until(lambda: "keepalives" in (env.status()["detail"] or ""))
    assert env.status()["state"] == "disconnected"


async def test_disconnect_stops_connector(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.hub.twitch_auth.disconnect()
    await until(lambda: env.status()["state"] == "disabled")
    assert "Connect your Twitch account" in env.status()["detail"]


def test_package_exports():
    assert twitch_pkg.TwitchConnector is eventsub.TwitchConnector


async def test_revoked_sign_in_while_connecting(env: Env):
    """A rejected refresh inside the connector disconnects without deadlocking it."""
    await until(lambda: env.status()["state"] == "connected")
    env.twitch.expire_all()
    env.twitch.refresh_tokens.clear()
    await env.hub.twitch.restart()
    await until(lambda: env.status()["state"] == "disabled")
    assert env.hub.twitch_auth.tokens() is None
