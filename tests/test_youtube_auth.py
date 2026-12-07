import base64
import hashlib
import json
from collections.abc import Iterator
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from youtube_fake import CHANNEL_ID, CLIENT_ID, CLIENT_SECRET, FakeGoogle, use_google_hosts

from conftest import BASE_URL, LOCAL
from stream_hub.app import create_app
from stream_hub.config import Bootstrap
from stream_hub.connectors import AuthError
from stream_hub.secret_store import MemorySecretStore
from stream_hub.youtube.quota import quota_day


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    use_google_hosts(monkeypatch)
    return FakeGoogle()


@pytest.fixture
def app_client(bootstrap: Bootstrap, secrets: MemorySecretStore, google: FakeGoogle) -> Iterator[TestClient]:
    app = create_app(bootstrap, secrets=secrets, http_transport=google.transport())
    with TestClient(app, base_url=BASE_URL, client=LOCAL, follow_redirects=False) as c:
        yield c


def configure(c: TestClient) -> None:
    assert c.put("/api/settings/accounts", json={"youtube_client_id": CLIENT_ID}).status_code == 200
    assert c.put("/api/secrets/youtube_client_secret", json={"value": CLIENT_SECRET}).status_code == 200


def start_state(c: TestClient, **params: str) -> tuple[str, dict[str, str]]:
    start = c.get("/auth/youtube/start", params=params)
    assert start.status_code == 302
    q = {k: v[0] for k, v in parse_qs(urlparse(start.headers["location"]).query).items()}
    return q["state"], q


def connect(c: TestClient) -> None:
    configure(c)
    state, _ = start_state(c)
    done = c.get("/auth/youtube/callback", params={"code": "good-code", "state": state})
    assert done.status_code == 302 and done.headers["location"] == "/#/settings", done.text


def test_start_needs_credentials(app_client: TestClient):
    r = app_client.get("/auth/youtube/start")
    assert r.status_code == 400 and "client ID" in r.text and "YouTube" in r.text
    status = app_client.get("/api/youtube/auth").json()
    assert status["configured"] is False
    assert status["redirect_uri"] == "http://localhost:3000/auth/youtube/callback"


def test_authorize_url(app_client: TestClient):
    configure(app_client)
    location = app_client.get("/auth/youtube/start").headers["location"]
    url = urlparse(location)
    assert url.netloc == "accounts.google.com" and url.path == "/o/oauth2/v2/auth"
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert q["client_id"] == CLIENT_ID
    assert q["redirect_uri"] == "http://localhost:3000/auth/youtube/callback"
    assert q["scope"] == "https://www.googleapis.com/auth/youtube.readonly"
    assert q["access_type"] == "offline" and "consent" in q["prompt"].split()
    assert q["response_type"] == "code" and q["code_challenge_method"] == "S256"


def test_connect_uses_pkce_and_stores_tokens_privately(
    app_client: TestClient, google: FakeGoogle, secrets: MemorySecretStore
):
    configure(app_client)
    state, q = start_state(app_client)
    assert app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": state}).status_code == 302
    verifier = google.last_code_verifier or ""
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == q["code_challenge"]

    status = app_client.get("/api/youtube/auth").json()
    assert status["connected"] and status["channel_id"] == CHANNEL_ID and status["channel_title"] == "Streamer"
    stored = json.loads(secrets.get("youtube_tokens") or "{}")
    assert stored["refresh_token"] == "1//refresh-1"
    text = app_client.get("/api/youtube/auth").text
    assert "refresh-1" not in text and "access-1" not in text
    assert "youtube_tokens" not in app_client.get("/api/secrets").json()
    assert app_client.get("/api/secrets").json()["youtube_client_secret"]["set"] is True
    assert app_client.put("/api/secrets/youtube_tokens", json={"value": "x"}).status_code == 404
    # Identifying the channel cost one unit.
    hub = app_client.app.state.hub
    assert app_client.portal.call(hub.db.get_quota, quota_day(), "youtube") >= 1


def test_state_is_single_use_and_checked(app_client: TestClient):
    configure(app_client)
    r = app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": "forged"})
    assert r.status_code == 400 and "expired" in r.text
    state, _ = start_state(app_client)
    assert app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": state}).status_code == 302
    assert app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": state}).status_code == 400


def test_callback_reports_cancel(app_client: TestClient):
    r = app_client.get("/auth/youtube/callback", params={"error": "access_denied"})
    assert r.status_code == 400 and "cancelled" in r.text


def test_scope_not_granted(app_client: TestClient, google: FakeGoogle):
    google.scope = "openid"
    configure(app_client)
    state, _ = start_state(app_client)
    r = app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 400 and "tick the YouTube permission" in r.text
    assert not app_client.get("/api/youtube/auth").json()["connected"]


def test_account_without_channel(app_client: TestClient, google: FakeGoogle):
    google.channels = []
    configure(app_client)
    state, _ = start_state(app_client)
    r = app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 400 and "no YouTube channel" in r.text
    assert google.revoked == ["1//refresh-1"]


def test_sign_in_routes_are_local_only(bootstrap: Bootstrap, secrets: MemorySecretStore):
    with TestClient(create_app(bootstrap, secrets=secrets), base_url=BASE_URL, client=LOCAL) as c:
        c.put("/api/settings/server", json={"lan_dashboard": True})
    lan = ("192.168.1.50", 50000)
    with TestClient(create_app(bootstrap, secrets=secrets), base_url=BASE_URL, client=lan) as c:
        token = secrets.get("lan_token")
        assert c.get("/auth/youtube/start", params={"token": token}).status_code == 403
        assert c.post(f"/api/youtube/disconnect?token={token}").status_code == 403
        assert c.post(f"/api/youtube/client-json?token={token}", json={}).status_code == 403
        assert c.get("/api/youtube/auth", params={"token": token}).status_code == 200
        assert c.get("/api/youtube/status", params={"token": token}).status_code == 200


def test_disconnect_revokes(app_client: TestClient, google: FakeGoogle, secrets: MemorySecretStore):
    connect(app_client)
    status = app_client.post("/api/youtube/disconnect").json()
    assert not status["connected"]
    assert google.revoked == ["1//refresh-1"]
    assert secrets.get("youtube_tokens") is None


def test_expired_token_refreshes(app_client: TestClient, google: FakeGoogle):
    connect(app_client)
    auth = app_client.app.state.hub.youtube_auth
    google.expire_all()
    resp = app_client.portal.call(auth.api, "channels.list", "/channels", {"part": "snippet", "mine": "true"})
    assert resp.status_code == 200
    assert auth.tokens().access_token == "ya29.access-2"
    assert auth.tokens().refresh_token == "1//refresh-1"  # kept


def test_rejected_refresh_disconnects_and_mentions_testing_mode(app_client: TestClient, google: FakeGoogle):
    connect(app_client)
    auth = app_client.app.state.hub.youtube_auth
    google.expire_all()
    google.refresh_tokens.clear()
    with pytest.raises(AuthError):
        app_client.portal.call(auth.api, "channels.list", "/channels", {"part": "snippet", "mine": "true"})
    status = app_client.get("/api/youtube/auth").json()
    assert not status["connected"] and "In production" in status["error"]


def test_client_json_upload(app_client: TestClient, secrets: MemorySecretStore):
    data = {"installed": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "redirect_uris": ["http://localhost"]}}
    status = app_client.post("/api/youtube/client-json", json=data).json()
    assert status["configured"] is True
    assert secrets.get("youtube_client_secret") == CLIENT_SECRET
    assert app_client.get("/api/settings/accounts").json()["values"]["youtube_client_id"] == CLIENT_ID
    web = {"web": {"client_id": "x", "client_secret": "y"}}
    r = app_client.post("/api/youtube/client-json", json=web)
    assert r.status_code == 422 and "Desktop app" in r.json()["detail"]
    assert app_client.post("/api/youtube/client-json", json={"nope": 1}).status_code == 422


def test_returns_to_wizard(app_client: TestClient):
    configure(app_client)
    state, _ = start_state(app_client, then="wizard")
    done = app_client.get("/auth/youtube/callback", params={"code": "good-code", "state": state})
    assert done.headers["location"] == "/#/wizard"


def test_snapshot_and_status_include_quota(app_client: TestClient):
    snap = app_client.get("/api/snapshot").json()
    assert snap["youtube"]["quota"]["budget"] == 10000 and snap["youtube"]["broadcasts"] == []
    status = app_client.get("/api/youtube/status").json()
    assert status["quota"]["state"] == "ok" and status["chat_interval_seconds"] == 10
