import asyncio
import json
import math
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from youtube_fake import CHANNEL_ID, CLIENT_ID, CLIENT_SECRET, FakeGoogle, broadcast, google_error, use_google_hosts

from stream_hub.app import Hub
from stream_hub.config import Bootstrap
from stream_hub.models import EventKind, HubEvent, Platform
from stream_hub.secret_store import MemorySecretStore
from stream_hub.youtube import ChatMapper, YouTubeConnector
from stream_hub.youtube.quota import quota_day


async def until(cond: Callable[[], bool], timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


class Env:
    def __init__(self, hub: Hub, google: FakeGoogle) -> None:
        self.hub, self.google = hub, google
        self.events: list[HubEvent] = []

    @property
    def yt(self) -> YouTubeConnector:
        return self.hub.youtube

    def status(self) -> dict[str, Any]:
        return next(s for s in self.hub.status.snapshot() if s["name"] == "youtube")

    def of(self, kind: EventKind) -> list[HubEvent]:
        return [e for e in self.events if e.kind == kind]

    def recheck(self) -> None:
        self.yt._recheck.set()


def make_hub(tmp_path: Path, google: FakeGoogle, secrets: MemorySecretStore | None = None) -> Hub:
    if secrets is None:
        secrets = MemorySecretStore()
        secrets.set("youtube_client_secret", CLIENT_SECRET)
        tokens = google.issue()
        secrets.set("youtube_tokens", json.dumps({
            "access_token": tokens["access_token"], "refresh_token": tokens["refresh_token"],
            "expires_at": time.time() + 3000, "channel_id": CHANNEL_ID, "channel_title": "Streamer",
            "scopes": tokens["scope"].split(),
        }))
    bootstrap = Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")
    return Hub(bootstrap, secrets=secrets, http_transport=google.transport())


async def fast_interval(_: int | None) -> float:
    return 0.01


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    use_google_hosts(monkeypatch)
    google = FakeGoogle()
    hub = make_hub(tmp_path, google)
    monkeypatch.setattr(hub.youtube, "chat_interval", fast_interval)
    e = Env(hub, google)

    async def append(ev: HubEvent) -> None:
        e.events.append(ev)

    hub.bus.on_event(append)
    await hub.start()
    await hub.settings.update("chat", {"bot_names": "StreamBot"})
    await hub.settings.update("accounts", {"youtube_client_id": CLIENT_ID})  # restarts the connector
    try:
        yield e
    finally:
        await hub.stop()


def text_message(id_: str, text: str, name: str = "@pixelpaws", channel: str = "UC-viewer", **author: Any) -> dict:
    return {
        "id": id_,
        "snippet": {"type": "textMessageEvent", "publishedAt": "2026-12-06T19:00:00.123+00:00",
                    "displayMessage": text, "textMessageDetails": {"messageText": text}},
        "authorDetails": {"channelId": channel, "displayName": name, **author},
    }


def event_message(id_: str, type_: str, details_key: str, details: dict, name: str = "@fan") -> dict:
    return {
        "id": id_,
        "snippet": {"type": type_, "publishedAt": "2026-12-06T19:01:00Z", details_key: details},
        "authorDetails": {"channelId": f"UC-{id_}", "displayName": name},
    }


async def test_connects_and_waits_while_offline(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    assert env.status()["detail"].startswith("Connected as Streamer. Not live")
    # Not live: only the broadcast check, never chat.
    assert env.google.calls("/liveBroadcasts") and not env.google.calls("/liveChat/messages")
    assert not env.hub.sessions.live


async def test_goes_live_reads_chat_and_goes_offline(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.broadcasts = [broadcast("b1", "Friday stream")]
    env.google.chat_pages["chat-b1"] = [{"items": [
        text_message("m1", "hello"),
        text_message("m2", "beep", name="StreamBot", channel="UC-bot", isChatModerator=True),
    ]}]
    env.recheck()
    await until(lambda: Platform.YOUTUBE in env.hub.sessions.live)
    assert env.hub.sessions.live[Platform.YOUTUBE].isoformat() == "2026-12-06T18:00:00+00:00"
    await until(lambda: len(env.of(EventKind.CHAT)) == 2)
    hello, bot = env.of(EventKind.CHAT)
    assert hello.id == "youtube-m1" and hello.platform == Platform.YOUTUBE and hello.payload == {"text": "hello"}
    assert hello.user is not None and hello.user.display_name == "@pixelpaws" and hello.user.login == "pixelpaws"
    assert hello.user.id == "UC-viewer" and not hello.user.is_bot
    assert hello.ts.isoformat() == "2026-12-06T19:00:00.123000+00:00"
    assert bot.user is not None and bot.user.is_bot and bot.user.badges == ["moderator"]
    assert hello.session_id == env.hub.sessions.session_id is not None
    await until(lambda: "Live (horizontal)" in env.status()["detail"])

    # The chat ends: the broadcast is checked straight away and the platform goes offline.
    env.google.broadcasts = []
    env.google.chat_errors["chat-b1"] = google_error(403, "liveChatEnded", "The live chat is no longer live.")
    await until(lambda: any(not e.payload["live"] for e in env.of(EventKind.STREAM_STATE)))
    offline = [e for e in env.of(EventKind.STREAM_STATE) if not e.payload["live"]]
    assert offline[-1].platform == Platform.YOUTUBE and Platform.YOUTUBE not in env.hub.sessions.live
    assert env.hub.sessions.session_id is None


async def test_dedupes_messages(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.broadcasts = [broadcast("b1")]
    env.google.chat_pages["chat-b1"] = [
        {"items": [text_message("m1", "hi")]},
        {"items": [text_message("m1", "hi"), text_message("m2", "again")]},
    ]
    env.recheck()
    await until(lambda: len(env.of(EventKind.CHAT)) == 2)
    await asyncio.sleep(0.1)
    assert [e.id for e in env.of(EventKind.CHAT)] == ["youtube-m1", "youtube-m2"]


async def test_event_mapping(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.broadcasts = [broadcast("b1")]
    env.google.chat_pages["chat-b1"] = [{"items": [
        event_message("s1", "superChatEvent", "superChatDetails", {
            "amountMicros": "5000000", "currency": "USD", "amountDisplayString": "$5.00",
            "userComment": "great stream", "tier": 2}),
        event_message("s2", "superStickerEvent", "superStickerDetails", {
            "amountMicros": "2000000", "currency": "EUR", "amountDisplayString": "€2.00", "tier": 1,
            "superStickerMetadata": {"stickerId": "st1", "altText": "Dancing cat", "altTextLanguage": "en"}}),
        event_message("n1", "newSponsorEvent", "newSponsorDetails", {"memberLevelName": "Gold", "isUpgrade": False}),
        event_message("ms1", "memberMilestoneChatEvent", "memberMilestoneChatDetails", {
            "memberLevelName": "Gold", "memberMonth": 12, "userComment": "a year!"}),
        event_message("g1", "membershipGiftingEvent", "membershipGiftingDetails", {
            "giftMembershipsCount": 5, "giftMembershipsLevelName": "Gold"}),
        event_message("gr1", "giftMembershipReceivedEvent", "giftMembershipReceivedDetails", {
            "memberLevelName": "Gold", "gifterChannelId": "UC-g1"}),
        event_message("d1", "messageDeletedEvent", "messageDeletedDetails", {"deletedMessageId": "m1"}),
    ]}]
    env.recheck()
    await until(lambda: bool(env.of(EventKind.GIFT_MEMBERS)))
    await asyncio.sleep(0.05)
    sc = env.of(EventKind.SUPERCHAT)[0]
    assert sc.payload == {"amount": 5.0, "currency": "USD", "display": "$5.00", "message": "great stream", "tier": 2}
    st = env.of(EventKind.SUPERSTICKER)[0]
    assert st.payload["sticker"] == "Dancing cat" and st.payload["display"] == "€2.00" and st.payload["amount"] == 2.0
    assert env.of(EventKind.MEMBER)[0].payload == {"level": "Gold", "upgrade": False}
    assert env.of(EventKind.MEMBER_MILESTONE)[0].payload == {"months": 12, "level": "Gold", "message": "a year!"}
    gift = env.of(EventKind.GIFT_MEMBERS)[0]
    assert gift.payload == {"count": 5, "level": "Gold"} and gift.user is not None and gift.user.display_name == "@fan"
    kinds = [e.kind for e in env.events if e.kind not in (EventKind.STREAM_STATE,)]
    assert kinds.count(EventKind.MEMBER) == 1 and len(kinds) == 6  # one per recipient is skipped
    assert env.of(EventKind.CHAT_DELETE)[0].payload == {"message_id": "youtube-m1"}
    rows = await env.hub.db.feed(limit=50)
    assert {r["kind"] for r in rows} >= {"superchat", "supersticker", "member", "member_milestone", "gift_members"}


async def test_vertical_broadcast_by_stream_key_name(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.broadcasts = [broadcast("h1", "Friday stream"), broadcast("v1", "Friday stream", stream="key-v")]
    env.google.stream_names["key-v"] = "Vertical (Aitum)"
    env.google.chat_pages["chat-v1"] = [{"items": [text_message("vm1", "from phone")]}]
    env.google.chat_pages["chat-h1"] = [{"items": [text_message("hm1", "from desktop")]}]
    env.recheck()
    await until(lambda: {Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL} <= set(env.hub.sessions.live))
    await until(lambda: len(env.of(EventKind.CHAT)) == 2)
    by_id = {e.id: e.platform for e in env.of(EventKind.CHAT)}
    assert by_id == {"youtube-vm1": Platform.YOUTUBE_VERTICAL, "youtube-hm1": Platform.YOUTUBE}
    await until(lambda: "horizontal and vertical" in env.status()["detail"])
    # Stream keys are looked up once per broadcast.
    lookups = len(env.google.calls("/liveStreams"))
    env.recheck()
    await until(lambda: len(env.google.calls("/liveBroadcasts")) >= 3)
    assert len(env.google.calls("/liveStreams")) == lookups == 2

    # Only the vertical one ends.
    env.google.broadcasts = [broadcast("h1", "Friday stream")]
    env.recheck()
    await until(lambda: Platform.YOUTUBE_VERTICAL not in env.hub.sessions.live)
    assert Platform.YOUTUBE in env.hub.sessions.live


async def test_vertical_by_title_and_excluded(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.hub.settings.update("platforms", {"youtube_include_vertical": False})
    await until(lambda: env.status()["state"] == "connected")
    env.google.broadcasts = [broadcast("h1", "Stream"), broadcast("v1", "Stream #shorts")]
    env.recheck()
    await until(lambda: Platform.YOUTUBE in env.hub.sessions.live)
    await asyncio.sleep(0.1)
    assert Platform.YOUTUBE_VERTICAL not in env.hub.sessions.live
    chat_ids = {r.url.params.get("liveChatId") for r in env.google.calls("/liveChat/messages")}
    assert chat_ids == {"chat-h1"}


async def test_quota_counted_and_budget_stops_polling(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.broadcasts = [broadcast("b1")]
    env.recheck()
    await until(lambda: len(env.google.calls("/liveChat/messages")) >= 3)
    used = await env.hub.db.get_quota(quota_day(), "youtube")
    expected = (len(env.google.calls("/liveBroadcasts")) + len(env.google.calls("/liveStreams"))
                + len(env.google.calls("/channels")) + 5 * len(env.google.calls("/liveChat/messages")))
    assert used >= expected - 5  # a request may be in flight

    await env.hub.settings.update("platforms", {"youtube_quota_budget": 100})
    await until(lambda: "quota budget is used up" in (env.status()["detail"] or ""))
    count = len(env.google.requests)
    await asyncio.sleep(0.2)
    assert len(env.google.requests) == count
    info = await env.yt.info()
    assert info["quota"]["state"] == "exhausted"


async def test_google_quota_exceeded(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.quota_exceeded = True
    env.recheck()
    await until(lambda: "quota budget is used up" in (env.status()["detail"] or ""))
    assert (await env.hub.youtube_quota.snapshot())["state"] == "exhausted"


async def test_subscriber_count(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    assert not env.google.calls("/channels")  # not polled while offline
    env.google.broadcasts = [broadcast("b1")]
    env.recheck()
    await until(lambda: env.yt.subscribers == 1000)
    env.google.subscribers = 1012
    env.yt._subs_checked = -math.inf  # monotonic() starts at boot, so 0.0 can still look recent
    env.recheck()
    await until(lambda: env.yt.subscribers == 1012)
    info = await env.yt.info()
    assert info["subscribers_gained"] == 12 and info["broadcasts"][0]["id"] == "b1"


async def test_expired_token_refreshes_during_polling(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.expire_all()
    env.google.broadcasts = [broadcast("b1")]
    env.recheck()
    await until(lambda: Platform.YOUTUBE in env.hub.sessions.live)
    assert env.hub.youtube_auth.tokens().access_token != "ya29.access-1"


async def test_revoked_sign_in_stops_with_error(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    env.google.expire_all()
    env.google.refresh_tokens.clear()
    env.recheck()
    await until(lambda: env.status()["state"] in ("error", "disabled"))
    await until(lambda: "Connect your YouTube account" in (env.status()["detail"] or ""))
    assert "In production" in (env.hub.youtube_auth.status()["error"] or "")


async def test_disabled_in_settings(env: Env):
    await until(lambda: env.status()["state"] == "connected")
    await env.hub.settings.update("platforms", {"youtube_enabled": False})
    await until(lambda: env.status()["state"] == "disabled")
    assert env.status()["detail"] == "Turned off in Settings, Platforms"


async def test_stop_is_prompt_while_waiting(env: Env):
    env.google.broadcasts = [broadcast("b1")]
    env.recheck()
    await until(lambda: Platform.YOUTUBE in env.hub.sessions.live)
    started = time.monotonic()
    await env.yt.stop()
    assert time.monotonic() - started < 1
    assert not env.yt.broadcasts


async def test_resumed_session_confirmed_on_connect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    use_google_hosts(monkeypatch)
    google = FakeGoogle()
    google.broadcasts = [broadcast("b1")]
    hub = make_hub(tmp_path, google)
    await hub.start()
    await hub.settings.update("accounts", {"youtube_client_id": CLIENT_ID})
    await until(lambda: Platform.YOUTUBE in hub.sessions.live)
    await until(lambda: hub.sessions.session_id is not None)
    await asyncio.sleep(0.1)  # live state saved
    session = hub.sessions.session_id
    secrets = hub.secrets
    await hub.stop()

    # Restart within the resume window, still live: the session continues once confirmed.
    hub = make_hub(tmp_path, google, secrets)  # type: ignore[arg-type]
    await hub.start()
    try:
        assert hub.sessions.session_id == session and Platform.YOUTUBE in hub.sessions.unconfirmed
        await until(lambda: Platform.YOUTUBE not in hub.sessions.unconfirmed)
        assert hub.sessions.session_id == session and Platform.YOUTUBE in hub.sessions.live
    finally:
        await hub.stop()

    # Restart again after the broadcast ended: the session closes.
    google.broadcasts = []
    hub = make_hub(tmp_path, google, secrets)  # type: ignore[arg-type]
    await hub.start()
    try:
        await until(lambda: hub.sessions.session_id is None)
        assert not hub.sessions.live
    finally:
        await hub.stop()


def test_mapper_without_author():
    mapper = ChatMapper()
    e = mapper.map({"id": "x", "snippet": {"type": "textMessageEvent", "displayMessage": "hi"}}, Platform.YOUTUBE)
    assert e is not None and e.user is None and e.payload == {"text": "hi"}


MODERATOR = {"channelId": "UCmod", "displayName": "@mod", "isChatModerator": True}


def test_deleted_message_names_the_hub_id():
    e = ChatMapper().map({
        "id": "del-1", "authorDetails": MODERATOR,
        "snippet": {"type": "messageDeletedEvent", "publishedAt": "2026-12-06T19:00:00Z",
                    "messageDeletedDetails": {"deletedMessageId": "LCC.abc"}},
    }, Platform.YOUTUBE_VERTICAL)
    assert e is not None and e.kind == EventKind.CHAT_DELETE
    assert e.id == "youtube-del-1" and e.platform == Platform.YOUTUBE_VERTICAL
    # The author is the moderator, not the person whose message was removed.
    assert e.payload == {"message_id": "youtube-LCC.abc"} and e.user is None


def test_banned_user_clears_their_messages():
    e = ChatMapper().map({
        "id": "ban-1", "authorDetails": MODERATOR,
        "snippet": {"type": "userBannedEvent", "userBannedDetails": {
            "bannedUserDetails": {"channelId": "UCtroll", "displayName": "troll"},
            "banType": "temporary", "banDurationSeconds": 300}},
    }, Platform.YOUTUBE)
    assert e is not None and e.kind == EventKind.CHAT_CLEAR and e.user is None
    assert e.payload == {"user_id": "UCtroll", "ban": "temporary", "seconds": 300}


@pytest.mark.parametrize("snippet", [
    {"type": "messageDeletedEvent", "messageDeletedDetails": {}},
    {"type": "userBannedEvent", "userBannedDetails": {"bannedUserDetails": {}}},
])
def test_removals_without_a_target_are_skipped(snippet: dict[str, Any]):
    assert ChatMapper().map({"id": "x", "snippet": snippet}, Platform.YOUTUBE) is None
