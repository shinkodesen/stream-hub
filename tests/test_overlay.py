"""The OBS overlay: /overlay/ files and the filtered /ws/overlay feed."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stream_hub import overlay
from stream_hub.app import create_app
from stream_hub.config import Bootstrap, load_bootstrap, save_bootstrap
from stream_hub.fake import FAKE_KINDS
from stream_hub.models import EventKind
from stream_hub.secret_store import MemorySecretStore

from .conftest import BASE_URL, LOCAL, WS_HEADERS

# Fake kinds the overlay must never receive.
PRIVATE_FAKES = ["transcript", "transcript_hidden"]


@pytest.fixture
def overlay_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "overlay"
    (folder / "chat").mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>all-in-one</title>", encoding="utf-8")
    (folder / "chat" / "index.html").write_text("<!doctype html><title>chat</title>", encoding="utf-8")
    return folder


@pytest.fixture
def client(bootstrap: Bootstrap, secrets: MemorySecretStore, overlay_dir: Path) -> Iterator[TestClient]:
    bootstrap.overlay_dir = overlay_dir
    app = create_app(bootstrap, secrets=secrets)
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        yield c


# ----- files -------------------------------------------------------------------


def test_overlay_pages_are_served(client: TestClient):
    r = client.get("/overlay/")
    assert r.status_code == 200 and "all-in-one" in r.text
    assert r.headers["cache-control"] == "no-cache"
    assert "chat" in client.get("/overlay/chat/").text


def test_overlay_without_slash_redirects_and_keeps_the_query(client: TestClient):
    r = client.get("/overlay?layout=mine", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/overlay/?layout=mine"


def test_overlay_files_follow_the_access_rules(client: TestClient):
    r = client.get("/overlay/", headers={"host": "evil.example"})
    assert r.status_code == 400


def test_missing_overlay_folder_turns_overlay_off(bootstrap: Bootstrap, secrets: MemorySecretStore, tmp_path: Path):
    bootstrap.overlay_dir = tmp_path / "nowhere"
    with TestClient(create_app(bootstrap, secrets=secrets), base_url=BASE_URL, client=LOCAL) as c:
        assert c.get("/overlay/chat/").status_code == 404


def test_overlay_dir_round_trips_through_the_config_file(tmp_path: Path):
    path = tmp_path / "stream-hub.toml"
    save_bootstrap(Bootstrap(path=path, data_dir=tmp_path / "data", overlay_dir=Path(r"C:\Some Folder\overlay")))
    assert load_bootstrap(path).overlay_dir == Path(r"C:\Some Folder\overlay")
    save_bootstrap(Bootstrap(path=path, data_dir=tmp_path / "data"))
    loaded = load_bootstrap(path)
    assert loaded.overlay_dir is None and loaded.overlay_path.name == "overlay"


def test_config_file_saved_with_a_byte_order_mark_still_loads(tmp_path: Path):
    """The README says to add [overlay] by hand; Notepad or PowerShell may add a BOM."""
    path = tmp_path / "stream-hub.toml"
    path.write_text("[server]\nport = 3001\n\n[overlay]\ndir = 'C:\\x'\n", encoding="utf-8-sig")
    loaded = load_bootstrap(path)
    assert loaded.port == 3001 and loaded.overlay_dir == Path("C:\\x")


# ----- feed --------------------------------------------------------------------


def test_hello_has_live_state_and_nothing_private(client: TestClient):
    with client.websocket_connect("/ws/overlay", headers=WS_HEADERS) as ws:
        hello = ws.receive_json()
    assert hello["type"] == "hello"
    data = hello["data"]
    assert set(data) == {"version", "protocol", "live", "badges"}
    assert data["live"]["platforms"]["twitch"] == {"live": False, "since": None}
    assert data["badges"] == {"twitch": {}}  # Twitch isn't connected in this test


def test_chat_removals_reach_the_overlay(client: TestClient):
    with client.websocket_connect("/ws/overlay", headers=WS_HEADERS) as ws:
        ws.receive_json()  # hello
        chat = client.post("/api/dev/fake-event", json={"kind": "chat"}).json()
        assert ws.receive_json()["data"]["id"] == chat["id"]
        client.post("/api/dev/fake-event", json={"kind": "chat_delete"})
        delete = ws.receive_json()["data"]
        assert delete["kind"] == "chat_delete" and delete["payload"]["message_id"] == chat["id"]
        client.post("/api/dev/fake-event", json={"kind": "chat_clear"})
        assert ws.receive_json()["data"]["kind"] == "chat_clear"


def test_badge_notice_becomes_a_badges_message():
    images = {"subscriber/12": {"url": "u", "url2x": "u2", "title": "Sub"}}
    msg = overlay.to_overlay({"type": "twitch.badges", "data": {"images": images}}, hub=None)  # type: ignore[arg-type]
    assert msg == {"type": "badges", "data": {"twitch": images}}


def test_public_events_pass_and_private_ones_never_do(client: TestClient):
    with client.websocket_connect("/ws/overlay", headers=WS_HEADERS) as ws:
        ws.receive_json()  # hello
        for kind in PRIVATE_FAKES:
            assert client.post("/api/dev/fake-event", json={"kind": kind}).status_code == 200
        assert client.post("/api/markers", json={"label": "secret"}).status_code == 200
        assert client.put("/api/settings/server", json={"log_level": "DEBUG"}).status_code == 200
        sent = client.post("/api/dev/fake-event", json={"kind": "follow"}).json()

        # Everything private was dropped, so the next message is the follow.
        msg = ws.receive_json()
        assert msg["type"] == "event" and msg["data"]["id"] == sent["id"]
        assert msg["data"]["kind"] == "follow"


def test_going_live_sends_live_with_start_time(client: TestClient):
    with client.websocket_connect("/ws/overlay", headers=WS_HEADERS) as ws:
        ws.receive_json()  # hello
        client.post("/api/dev/fake-event", json={"kind": "twitch_live"})
        msg = ws.receive_json()
        assert msg["type"] == "live"
        twitch = msg["data"]["platforms"]["twitch"]
        assert twitch["live"] is True and twitch["since"].endswith("Z")
        assert msg["data"]["session_started_at"] is not None
        # The stream_state event itself isn't an overlay event.
        sent = client.post("/api/dev/fake-event", json={"kind": "cheer"}).json()
        assert ws.receive_json()["data"]["id"] == sent["id"]

    with client.websocket_connect("/ws/overlay", headers=WS_HEADERS) as ws:
        assert ws.receive_json()["data"]["live"]["platforms"]["twitch"]["live"] is True


@pytest.mark.parametrize("origin", ["https://evil.example", "null"])
def test_overlay_feed_rejects_other_sites_and_local_files(client: TestClient, origin: str):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/overlay", headers={**WS_HEADERS, "origin": origin}) as ws:
            ws.receive_json()


def test_overlay_feed_accepts_its_own_pages(client: TestClient):
    headers = {**WS_HEADERS, "origin": "http://127.0.0.1:3000"}
    with client.websocket_connect("/ws/overlay", headers=headers) as ws:
        assert ws.receive_json()["type"] == "hello"


# ----- the filter itself ----------------------------------------------------------


@pytest.mark.parametrize("kind", list(EventKind))
def test_every_event_kind_has_a_decision(kind: EventKind):
    """A new kind is private until it is added to PUBLIC_KINDS on purpose."""
    private = {EventKind.TRANSCRIPT, EventKind.MARKER, EventKind.SYSTEM, EventKind.OBS, EventKind.STREAM_STATE}
    assert (kind.value in overlay.PUBLIC_KINDS) is (kind not in private)


@pytest.mark.parametrize("platform", ["obs", "hub"])
def test_events_from_obs_or_the_hub_stay_private(platform: str):
    assert not overlay.is_public_event({"kind": "chat", "platform": platform})


@pytest.mark.parametrize("notice", ["status", "settings.changed", "obs", "obs.stats", "obs.meter",
                                    "transcription", "automation.run", "hello"])
def test_notices_are_dropped(notice: str):
    assert overlay.to_overlay({"type": notice, "data": {}}, hub=None) is None  # type: ignore[arg-type]


def test_all_audience_fakes_are_public():
    for name, (_, make) in FAKE_KINDS.items():
        event = make()
        if name in PRIVATE_FAKES or event.kind == EventKind.STREAM_STATE:
            continue
        assert overlay.is_public_event(event.model_dump(mode="json")), name
