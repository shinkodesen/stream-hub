import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stream_hub.fake import FAKE_KINDS, make_fake

from .conftest import WS_HEADERS


@pytest.mark.parametrize("kind", list(FAKE_KINDS))
def test_every_fake_kind_builds(kind: str):
    assert make_fake(kind).kind


def test_ws_hello_then_live_events(client: TestClient):
    with client.websocket_connect("/ws", headers=WS_HEADERS) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        assert hello["data"]["feed"] == [] and hello["data"]["wizard_completed"] is False
        assert {s["name"] for s in hello["data"]["status"]} >= {"twitch", "obs", "transcription"}

        r = client.post("/api/dev/fake-event", json={"kind": "follow"})
        assert r.status_code == 200
        msg = ws.receive_json()
        assert msg["type"] == "event" and msg["data"]["kind"] == "follow"
        assert msg["data"]["id"] == r.json()["id"]

        client.post("/api/dev/fake-event", json={"kind": "twitch_live"})
        types = [ws.receive_json()["type"] for _ in range(2)]
        assert types == ["live_state", "event"]

        client.put("/api/settings/server", json={"log_level": "DEBUG"})
        changed = ws.receive_json()
        assert changed["type"] == "settings.changed" and changed["data"]["section"] == "server"

    # Events were persisted and tagged with the session.
    feed = client.get("/api/feed").json()
    assert [f["kind"] for f in feed] == ["follow", "stream_state"]
    assert feed[0]["session_id"] is None and feed[1]["session_id"] is not None


def test_ws_rejects_cross_site_origin(client: TestClient):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={**WS_HEADERS, "origin": "https://evil.example"}) as ws:
            ws.receive_json()


def test_unknown_fake_kind(client: TestClient):
    assert client.post("/api/dev/fake-event", json={"kind": "nope"}).status_code == 404
