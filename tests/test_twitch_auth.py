from collections.abc import Iterator
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from twitch_fake import CLIENT_ID, CLIENT_SECRET, LOGIN, USER_ID, FakeTwitch

from conftest import BASE_URL, LOCAL
from stream_hub.app import create_app
from stream_hub.config import Bootstrap
from stream_hub.connectors import AuthError
from stream_hub.secret_store import MemorySecretStore


@pytest.fixture
def twitch() -> FakeTwitch:
    return FakeTwitch()


@pytest.fixture
def app_client(bootstrap: Bootstrap, secrets: MemorySecretStore, twitch: FakeTwitch) -> Iterator[TestClient]:
    app = create_app(bootstrap, secrets=secrets, http_transport=twitch.transport())
    with TestClient(app, base_url=BASE_URL, client=LOCAL, follow_redirects=False) as c:
        yield c


def configure(c: TestClient) -> None:
    assert c.put("/api/settings/accounts", json={"twitch_client_id": CLIENT_ID}).status_code == 200
    assert c.put("/api/secrets/twitch_client_secret", json={"value": CLIENT_SECRET}).status_code == 200


def connect(c: TestClient) -> None:
    configure(c)
    start = c.get("/auth/twitch/start")
    assert start.status_code == 302
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    done = c.get("/auth/twitch/callback", params={"code": "good-code", "state": state})
    assert done.status_code == 302 and done.headers["location"] == "/#/settings"


def test_start_needs_credentials(app_client: TestClient):
    r = app_client.get("/auth/twitch/start")
    assert r.status_code == 400 and "client ID" in r.text
    assert app_client.get("/api/twitch/auth").json()["configured"] is False


def test_authorize_url(app_client: TestClient):
    configure(app_client)
    location = app_client.get("/auth/twitch/start").headers["location"]
    url = urlparse(location)
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "id.twitch.tv" and url.path == "/oauth2/authorize"
    assert q["client_id"] == CLIENT_ID
    assert q["redirect_uri"] == "http://localhost:3000/auth/twitch/callback"
    assert "user:read:chat" in q["scope"].split() and q["response_type"] == "code"


def test_connect_stores_tokens_but_never_exposes_them(app_client: TestClient, secrets: MemorySecretStore):
    connect(app_client)
    status = app_client.get("/api/twitch/auth").json()
    assert status["connected"] and status["login"] == LOGIN and status["user_id"] == USER_ID
    assert status["display_name"] == "Streamer" and status["missing_scopes"] == []
    assert "access-1" in (secrets.get("twitch_tokens") or "")
    assert "access-1" not in app_client.get("/api/twitch/auth").text
    assert "twitch_tokens" not in app_client.get("/api/secrets").json()
    assert app_client.put("/api/secrets/twitch_tokens", json={"value": "x"}).status_code == 404


def test_callback_rejects_unknown_state(app_client: TestClient):
    configure(app_client)
    r = app_client.get("/auth/twitch/callback", params={"code": "good-code", "state": "forged"})
    assert r.status_code == 400 and "expired" in r.text
    assert not app_client.get("/api/twitch/auth").json()["connected"]


def test_state_is_single_use(app_client: TestClient):
    configure(app_client)
    state = parse_qs(urlparse(app_client.get("/auth/twitch/start").headers["location"]).query)["state"][0]
    assert app_client.get("/auth/twitch/callback", params={"code": "good-code", "state": state}).status_code == 302
    assert app_client.get("/auth/twitch/callback", params={"code": "good-code", "state": state}).status_code == 400


def test_callback_reports_cancel(app_client: TestClient):
    r = app_client.get("/auth/twitch/callback", params={"error": "access_denied", "error_description": "x"})
    assert r.status_code == 400 and "cancelled" in r.text


def test_missing_scopes_reported(app_client: TestClient, twitch: FakeTwitch):
    twitch.scopes = ["user:read:chat"]
    connect(app_client)
    missing = {m["scope"] for m in app_client.get("/api/twitch/auth").json()["missing_scopes"]}
    assert "bits:read" in missing and "user:read:chat" not in missing


def test_sign_in_routes_are_local_only(bootstrap: Bootstrap, secrets: MemorySecretStore):
    with TestClient(create_app(bootstrap, secrets=secrets), base_url=BASE_URL, client=LOCAL) as c:
        c.put("/api/settings/server", json={"lan_dashboard": True})
    lan = ("192.168.1.50", 50000)
    with TestClient(create_app(bootstrap, secrets=secrets), base_url=BASE_URL, client=lan) as c:
        token = secrets.get("lan_token")
        assert c.get("/auth/twitch/start", params={"token": token}).status_code == 403
        assert c.post(f"/api/twitch/disconnect?token={token}").status_code == 403
        assert c.get("/api/twitch/auth", params={"token": token}).status_code == 200


def test_disconnect_revokes(app_client: TestClient, twitch: FakeTwitch, secrets: MemorySecretStore):
    connect(app_client)
    status = app_client.post("/api/twitch/disconnect").json()
    assert not status["connected"]
    assert twitch.revoked == ["access-1"]
    assert secrets.get("twitch_tokens") is None


def test_helix_refreshes_expired_token(app_client: TestClient, twitch: FakeTwitch):
    connect(app_client)
    auth = app_client.app.state.hub.twitch_auth
    twitch.expire_all()

    resp = app_client.portal.call(auth.helix, "GET", "/streams")
    assert resp.status_code == 200
    assert auth.tokens().access_token == "access-2"
    assert auth.tokens().refresh_token == "refresh-2"


def test_validate_refreshes_and_rejected_refresh_disconnects(app_client: TestClient, twitch: FakeTwitch):
    connect(app_client)
    auth = app_client.app.state.hub.twitch_auth
    twitch.expire_all()
    assert app_client.portal.call(auth.validate) is True
    assert auth.tokens().access_token == "access-2"

    twitch.expire_all()
    twitch.refresh_tokens.clear()  # revoked on Twitch's side
    with pytest.raises(AuthError):
        app_client.portal.call(auth.validate)
    status = app_client.get("/api/twitch/auth").json()
    assert not status["connected"] and "Connect again" in status["error"]


def test_returns_to_wizard(app_client: TestClient):
    configure(app_client)
    start = app_client.get("/auth/twitch/start", params={"then": "wizard"})
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    done = app_client.get("/auth/twitch/callback", params={"code": "good-code", "state": state})
    assert done.headers["location"] == "/#/wizard"


def test_snapshot_has_chat_prefs(app_client: TestClient):
    snap = app_client.get("/api/snapshot").json()
    assert snap["chat_prefs"]["bot_messages"] == "dim" and snap["reply_default"] == "live"
