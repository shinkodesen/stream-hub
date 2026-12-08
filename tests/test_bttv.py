import httpx
import pytest

from stream_hub.twitch.bttv import BttvEmotes
from stream_hub.twitch.eventsub import EventMapper

BASE = "https://bttv.test/3"


def fake_bttv(channel_status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/3/cached/emotes/global":
            return httpx.Response(200, json=[{"id": "g1", "code": ":tf:"}, {"id": "g2", "code": "catJAM"}])
        if request.url.path == "/3/cached/users/twitch/1001":
            if channel_status != 200:
                return httpx.Response(channel_status, json={"message": "nope"})
            return httpx.Response(200, json={
                "channelEmotes": [{"id": "c1", "code": "locoChairStream"}, {"id": "c2", "code": "catJAM"}],
                "sharedEmotes": [{"id": "s1", "code": "KEKW"}],
            })
        return httpx.Response(404)
    return httpx.MockTransport(handle)


@pytest.fixture(autouse=True)
def bttv_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STREAM_HUB_BTTV_URL", BASE)


async def loaded(channel_status: int = 200) -> BttvEmotes:
    async with httpx.AsyncClient(transport=fake_bttv(channel_status)) as http:
        emotes = BttvEmotes(http)
        await emotes.load("1001")
    return emotes


async def test_loads_global_shared_and_channel_emotes():
    emotes = await loaded()
    assert emotes.emotes == {":tf:": "g1", "catJAM": "c2", "locoChairStream": "c1", "KEKW": "s1"}


async def test_channel_without_bttv_still_gets_globals():
    emotes = await loaded(404)
    assert emotes.emotes == {":tf:": "g1", "catJAM": "g2"}


async def test_failure_keeps_previous_list():
    emotes = await loaded()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as http:
        emotes.http = http
        await emotes.load("1001")
    assert "KEKW" in emotes.emotes


async def test_splits_text_into_emotes():
    emotes = await loaded()
    out = emotes.apply([
        {"type": "text", "text": "hi KEKW  catJAMs catJAM"},
        {"type": "emote", "text": "Kappa", "id": "25", "url": "x"},
    ])
    assert out == [
        {"type": "text", "text": "hi "},
        {"type": "emote", "text": "KEKW", "id": "s1", "source": "bttv", "url": "https://cdn.betterttv.net/emote/s1/1x"},
        {"type": "text", "text": "  catJAMs "},  # only whole words match
        {"type": "emote", "text": "catJAM", "id": "c2", "source": "bttv", "url": "https://cdn.betterttv.net/emote/c2/1x"},
        {"type": "emote", "text": "Kappa", "id": "25", "url": "x"},
    ]


async def test_chat_message_gets_bttv_fragments():
    emotes = await loaded()
    mapper = EventMapper(extra_emotes=emotes.apply)
    ev = {"message_id": "m1", "chatter_user_id": "5", "chatter_user_login": "viewer",
          "message": {"text": "locoChairStream", "fragments": [{"type": "text", "text": "locoChairStream"}]}}
    event = mapper.chat(ev, None)
    assert event.payload["text"] == "locoChairStream"
    assert event.payload["fragments"][0]["source"] == "bttv"

    plain = mapper.chat({**ev, "message": {"text": "hello", "fragments": []}}, None)
    assert "fragments" not in plain.payload
