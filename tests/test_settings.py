import pytest
from fastapi.testclient import TestClient

from stream_hub.access import host_header_allowed, is_loopback, origin_allowed
from stream_hub.app import create_app
from stream_hub.config import Bootstrap, load_bootstrap
from stream_hub.secret_store import MemorySecretStore

from .conftest import BASE_URL, LOCAL


def test_lists_sections_with_phases(client: TestClient):
    body = client.get("/api/settings").json()
    ids = [s["id"] for s in body["sections"]]
    assert "wizard" not in ids  # hidden
    server = next(s for s in body["sections"] if s["id"] == "server")
    assert server["available"] and server["values"]["port"] == 3000
    obs = next(s for s in body["sections"] if s["id"] == "obs")
    assert obs["available"] and obs["values"]["port"] == 4455
    touchportal = next(s for s in body["sections"] if s["id"] == "touchportal")
    assert touchportal["available"] and touchportal["phase"] == 5
    assert touchportal["values"]["port"] == 12136 and touchportal["values"]["enabled"] is False


def test_field_descriptors(client: TestClient):
    fields = {f["name"]: f for f in client.get("/api/settings/data").json()["fields"]}
    assert fields["retention_days"]["type"] == "int" and fields["retention_days"]["nullable"]
    assert fields["retention_days"]["min"] == 1
    assert fields["auto_backup"]["type"] == "enum" and fields["auto_backup"]["options"] == ["off", "daily", "weekly"]
    assert fields["auto_backup"]["labels"]["weekly"] == "Weekly"


def test_update_saves_and_reloads(bootstrap: Bootstrap, secrets: MemorySecretStore):
    app = create_app(bootstrap, secrets=secrets)
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        r = c.put("/api/settings/data", json={"retention_days": 30, "export_format": "csv"})
        assert r.status_code == 200
        assert r.json()["values"]["retention_days"] == 30

    # New app instance reads the same database.
    app2 = create_app(bootstrap, secrets=secrets)
    with TestClient(app2, base_url=BASE_URL, client=LOCAL) as c:
        values = c.get("/api/settings/data").json()["values"]
        assert values["retention_days"] == 30 and values["export_format"] == "csv"


def test_validation_errors_are_per_field(client: TestClient):
    r = client.put("/api/settings/server", json={"port": 80, "nope": 1})
    assert r.status_code == 422
    assert "nope" in r.json()["errors"]
    r = client.put("/api/settings/server", json={"port": 80})
    assert r.status_code == 422 and "port" in r.json()["errors"]


def test_restart_required_and_bootstrap_written(client: TestClient, bootstrap: Bootstrap):
    r = client.put("/api/settings/server", json={"port": 3100, "log_level": "DEBUG"})
    assert r.json()["restart_required"] == ["server.port"]
    assert bootstrap.path is not None and load_bootstrap(bootstrap.path).port == 3100
    # Changing it back clears the flag.
    r = client.put("/api/settings/server", json={"port": 3000})
    assert r.json()["restart_required"] == []


def test_reset_export_import(client: TestClient):
    client.put("/api/settings/data", json={"backup_keep": 3})
    exported = client.get("/api/settings-export").json()
    assert exported["sections"]["data"]["backup_keep"] == 3
    assert "wizard" not in exported["sections"]

    client.post("/api/settings/data/reset")
    assert client.get("/api/settings/data").json()["values"]["backup_keep"] == 8

    r = client.post("/api/settings-import", json=exported)
    assert r.status_code == 200
    assert client.get("/api/settings/data").json()["values"]["backup_keep"] == 3

    bad = {"sections": {"data": {"backup_keep": 0}, "bogus": {}}}
    r = client.post("/api/settings-import", json=bad)
    assert r.status_code == 422 and set(r.json()["errors"]) == {"data.backup_keep", "bogus"}


def test_wizard_state(client: TestClient):
    assert client.get("/api/snapshot").json()["wizard_completed"] is False
    client.put("/api/settings/wizard", json={"completed": True, "skipped_steps": ["twitch"]})
    assert client.get("/api/snapshot").json()["wizard_completed"] is True


def test_secrets_are_write_only(client: TestClient, secrets: MemorySecretStore):
    assert client.get("/api/secrets").json()["lan_token"]["set"] is False
    r = client.put("/api/secrets/lan_token", json={"value": "abc"})
    assert r.json()["lan_token"] == {"label": "LAN access token", "set": True}
    assert "abc" not in r.text
    assert client.put("/api/secrets/unknown", json={"value": "x"}).status_code == 404
    client.delete("/api/secrets/lan_token")
    assert secrets.get("lan_token") is None


def test_backup_now(client: TestClient):
    r = client.post("/api/data/backup")
    assert r.status_code == 200 and r.json()["backups"][0]["name"].startswith("stream-hub-")


def test_access_rules():
    assert is_loopback("127.0.0.1") and is_loopback("::1") and not is_loopback("192.168.1.5")
    assert host_header_allowed("localhost:3000", lan_enabled=False)
    assert host_header_allowed("[::1]:3000", lan_enabled=False)
    assert host_header_allowed("stream.localhost:3000", lan_enabled=False)
    assert host_header_allowed("Stream.LocalHost.", lan_enabled=False)
    assert origin_allowed("http://stream.localhost:3000", lan_enabled=False)
    assert not host_header_allowed("localhost.evil.example:3000", lan_enabled=True)
    assert not host_header_allowed("evillocalhost:3000", lan_enabled=True)
    assert not host_header_allowed("evil.example:3000", lan_enabled=True)
    assert not host_header_allowed("192.168.1.5:3000", lan_enabled=False)
    assert host_header_allowed("192.168.1.5:3000", lan_enabled=True)
    assert origin_allowed("http://localhost:5173", lan_enabled=False)
    assert not origin_allowed("https://evil.example", lan_enabled=False)


def test_rejects_foreign_host_header(client: TestClient):
    r = client.get("/api/health", headers={"host": "evil.example"})
    assert r.status_code == 400


def test_accepts_localhost_alias(client: TestClient):
    r = client.get("/api/health", headers={"host": "stream.localhost:3000"})
    assert r.status_code == 200
    with client.websocket_connect("/ws", headers={"host": "stream.localhost:3000", "origin": "http://stream.localhost:3000"}) as ws:
        assert ws.receive_json()["type"]


def test_lan_client_needs_token(bootstrap: Bootstrap, secrets: MemorySecretStore):
    secrets.set("lan_token", "tok")
    app = create_app(bootstrap, secrets=secrets)
    remote = ("192.168.1.20", 40000)
    with TestClient(app, base_url="http://192.168.1.5:3000", client=remote) as c:
        # LAN access off: the private-IP Host header is refused outright.
        assert c.get("/api/health").status_code == 400

    app2 = create_app(bootstrap, secrets=secrets)
    with TestClient(app2, base_url=BASE_URL, client=LOCAL) as c:
        c.put("/api/settings/server", json={"lan_dashboard": True})

    app3 = create_app(bootstrap, secrets=secrets)
    with TestClient(app3, base_url="http://192.168.1.5:3000", client=remote) as c:
        assert c.get("/api/health").status_code == 401
        assert c.get("/api/health?token=wrong").status_code == 401
        assert c.get("/api/health?token=tok").status_code == 200
        assert c.get("/api/health").status_code == 200  # cookie set
        assert c.post("/api/restart").status_code == 403  # local-only


def test_touchportal_view_pages(bootstrap: Bootstrap, secrets: MemorySecretStore):
    """/tp/chat and /tp/mic serve the dashboard app (which shows only that view); LAN rules still apply."""
    from stream_hub.app import STATIC_DIR

    if not (STATIC_DIR / "index.html").exists():
        pytest.skip("frontend not built")
    secrets.set("lan_token", "tok")
    app = create_app(bootstrap, secrets=secrets)
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        for view in ("chat", "mic"):
            r = c.get(f"/tp/{view}")
            assert r.status_code == 200
            assert '<div id="root">' in r.text
        assert c.get("/tp/nope").status_code == 404
        c.put("/api/settings/server", json={"lan_dashboard": True})

    app2 = create_app(bootstrap, secrets=secrets)
    remote = ("192.168.1.20", 40000)
    with TestClient(app2, base_url="http://192.168.1.5:3000", client=remote) as c:
        assert c.get("/tp/mic").status_code == 401
        assert c.get("/tp/mic?token=tok").status_code == 200
