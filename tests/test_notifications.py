from fastapi.testclient import TestClient

from conftest import WS_HEADERS


def test_notification_settings_reach_the_dashboard(client: TestClient):
    section = client.get("/api/settings/notifications").json()
    names = [f["name"] for f in section["fields"]]
    assert names[:3] == ["sound", "sound_volume", "desktop"] and "notify_raids" in names
    values = section["values"]
    assert values["notify_raids"] and not values["notify_follows"]  # follows would be too chatty by default

    assert client.put("/api/settings/notifications", json={"sound_volume": 101}).status_code == 422
    with client.websocket_connect("/ws", headers=WS_HEADERS) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["data"]["notify_prefs"]["sound_volume"] == 60
        assert client.put("/api/settings/notifications", json={"notify_follows": True}).status_code == 200
        msg = ws.receive_json()
        while msg["type"] != "settings.changed":
            msg = ws.receive_json()
        assert msg["data"]["section"] == "notifications" and msg["data"]["values"]["notify_follows"] is True
    assert client.get("/api/snapshot").json()["notify_prefs"]["notify_follows"] is True
