"""Session timeline: merged items, filters, time display and exports."""

import csv
import io
import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from stream_hub import timeline
from stream_hub.models import EventKind, HubEvent, Platform, User

T0 = datetime(2026, 12, 6, 19, 0, 0, tzinfo=timezone.utc)
VIEWER = User(id="1", login="viewer123", display_name="Viewer123", platform=Platform.TWITCH)


def ev(kind: EventKind, seconds: float, platform: Platform = Platform.TWITCH, user: User | None = VIEWER, **payload):
    return HubEvent(ts=T0 + timedelta(seconds=seconds), platform=platform, kind=kind, user=user, payload=payload)


def populate(client: TestClient) -> int:
    hub = client.app.state.hub
    events = [
        ev(EventKind.STREAM_STATE, 0, user=None, live=True),
        ev(EventKind.CHAT, 130, text="you got this"),
        ev(EventKind.TRANSCRIPT, 128, Platform.HUB, None, text="Alright chat, third attempt.", hidden=False),
        ev(EventKind.FOLLOW, 135),
        ev(EventKind.TRANSCRIPT, 140, Platform.HUB, None, text="mm", hidden=True),
        ev(EventKind.CHEER, 150, bits=500, message="Cheer500 nice | *wow*"),
        ev(EventKind.STREAM_STATE, 60, Platform.YOUTUBE, None, live=True),
        ev(EventKind.CHAT, 155, Platform.YOUTUBE,
           User(id="y", login="pixelpaws", display_name="PixelPaws", platform=Platform.YOUTUBE), text="hello, from \"YT\""),
    ]
    for e in events:
        client.portal.call(hub.bus.publish, e)
    return hub.sessions.session_id


def test_timeline_merges_everything_in_time_order(client: TestClient):
    sid = populate(client)
    r = client.get(f"/api/sessions/{sid}/timeline").json()
    assert r["session"]["id"] == sid
    assert r["defaults"] == {"time_display": "wall_clock", "export_format": "json"}
    kinds = [i["kind"] for i in r["items"]]
    assert kinds == ["stream_state", "stream_state", "transcript", "chat", "follow", "transcript", "cheer", "chat"]
    assert r["items"][5]["payload"]["hidden"] is True  # low-confidence voice is included; the page hides it
    assert client.get("/api/sessions/999/timeline").status_code == 404


def test_export_json_with_vod_offsets_and_filters(client: TestClient):
    sid = populate(client)
    r = client.get(f"/api/sessions/{sid}/export", params={"format": "json", "time": "twitch_vod"})
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"] and f"session-{sid}_" in r.headers["content-disposition"]
    doc = r.json()
    assert doc["time_display"] == "twitch_vod"
    items = doc["items"]
    assert [i["type"] for i in items] == ["events", "events", "voice", "chat", "events", "events", "chat"]
    assert items[2] == {
        "time": "0:02:08", "timestamp_utc": "2026-12-06T19:02:08.000Z", "type": "voice", "kind": "transcript",
        "platform": "hub", "user": "", "text": "Alright chat, third attempt.", "end_utc": None, "low_confidence": False,
    }
    assert items[4]["text"] == "followed" and items[4]["user"] == "Viewer123"
    assert items[5]["text"] == "cheered 500 bits: “Cheer500 nice | *wow*”"

    yt = client.get(f"/api/sessions/{sid}/export", params={"time": "youtube_vod", "types": "voice", "hidden": True}).json()
    assert [(i["time"], i["text"]) for i in yt["items"]] == [("0:01:08", "Alright chat, third attempt."), ("0:01:20", "mm")]

    found = client.get(f"/api/sessions/{sid}/export", params={"q": "PIXEL"}).json()["items"]
    assert [i["text"] for i in found] == ['hello, from "YT"']


def test_export_markdown_and_csv(client: TestClient):
    sid = populate(client)
    hub = client.app.state.hub
    client.put("/api/settings/data", json={"export_format": "markdown", "time_display": "twitch_vod"})
    md = client.get(f"/api/sessions/{sid}/export", params={"types": "chat,events,voice"})
    assert md.headers["content-type"].startswith("text/markdown")
    lines = md.text.splitlines()
    assert lines[0] == f"# Stream Hub session {sid}"
    assert "Times: Twitch VOD offset" in lines[2]
    assert "- **0:02:08** Voice: Alright chat, third attempt." in lines
    assert "- **0:02:10** Viewer123 (Twitch): you got this" in lines
    assert "- **0:02:15** Event (Twitch): Viewer123 followed" in lines
    assert r"- **0:02:30** Event (Twitch): Viewer123 cheered 500 bits: “Cheer500 nice \| \*wow\*”" in lines
    assert "mm" not in md.text.split("Voice: ")[-1]

    r = client.get(f"/api/sessions/{sid}/export", params={"format": "csv", "time": "wall_clock", "types": "chat"})
    assert r.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    assert [row["text"] for row in rows] == ["you got this", 'hello, from "YT"']
    assert rows[0]["time"] == (T0 + timedelta(seconds=130)).astimezone().strftime("%H:%M:%S")
    assert rows[1]["platform"] == "youtube" and rows[1]["user"] == "PixelPaws"
    assert hub.settings.data.export_format == "markdown"


def test_vod_offset_falls_back_without_that_platform():
    session = {"id": 1, "started_at": "2026-12-06T19:00:00.000Z", "ended_at": None,
               "twitch_started_at": "2026-12-06T19:00:00.000Z", "youtube_started_at": None}
    items = [{"id": "a", "ts": "2026-12-06T18:59:55.000Z", "platform": "hub", "kind": "transcript", "user": None,
              "payload": {"text": "testing testing"}}]
    assert timeline.format_time(items[0]["ts"], "twitch_vod", session) == "-0:00:05"
    content, _, name = timeline.export(session, items, "json", "youtube_vod")
    doc = json.loads(content)
    assert doc["time_display"] == "wall_clock" and "YouTube wasn't live" in doc["note"]
    assert name.endswith(".json")
    content, _, _ = timeline.export(session, items, "markdown", "youtube_vod")
    assert "_YouTube wasn't live this session, so times are wall-clock._" in content


def test_format_offset_and_descriptions():
    assert timeline.format_offset(3725.9) == "1:02:05"
    assert timeline.describe_event("gift_subs", "twitch", {"count": 1, "tier": "2000"}) == "gifted 1 Tier 2 sub"
    assert timeline.describe_event("raid", "twitch", {"viewers": 1}) == "raided with 1 viewer"
    assert timeline.describe_event("member", "youtube", {"level": "Member"}) == "became a member (Member)"
    assert timeline.describe_event("stream_state", "youtube", {"live": False}) == "YouTube went offline"
