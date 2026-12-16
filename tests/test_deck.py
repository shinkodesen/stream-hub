"""Deck buttons: the settings list, pressing, cooldowns and sounds reaching the overlay."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from stream_hub.app import create_app
from stream_hub.config import Bootstrap
from stream_hub.deck import MIN_CHAT_COOLDOWN, DeckButton, list_sounds
from stream_hub.secret_store import MemorySecretStore

from .conftest import BASE_URL, LOCAL, WS_HEADERS


@pytest.fixture
def overlay_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "overlay"
    (folder / "sounds").mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (folder / "sounds" / "airhorn.mp3").write_bytes(b"ID3")
    (folder / "sounds" / "Ding.WAV").write_bytes(b"RIFF")
    (folder / "sounds" / "README.md").write_text("not a sound", encoding="utf-8")
    return folder


@pytest.fixture
def client(bootstrap: Bootstrap, secrets: MemorySecretStore, overlay_dir: Path) -> Iterator[TestClient]:
    bootstrap.overlay_dir = overlay_dir
    app = create_app(bootstrap, secrets=secrets)
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        yield c


def _save(client: TestClient, *buttons: dict) -> dict:
    r = client.put("/api/deck", json={"buttons": list(buttons)})
    assert r.status_code == 200, r.text
    return r.json()


# ----- model -------------------------------------------------------------------


def test_button_needs_a_target_for_its_action():
    with pytest.raises(ValidationError, match="Pick the sound file"):
        DeckButton(label="Horn", action="sound")
    with pytest.raises(ValidationError, match="Pick the scene"):
        DeckButton(label="BRB", action="obs_scene")


def test_sound_target_cannot_leave_the_folder():
    for bad in ("../secret.mp3", "sub/a.mp3", "..\\a.mp3", ".hidden.mp3"):
        with pytest.raises(ValidationError, match="sounds folder"):
            DeckButton(label="x", action="sound", target=bad)


def test_chat_buttons_need_a_message_and_a_cooldown():
    with pytest.raises(ValidationError, match="chat message"):
        DeckButton(label="Discord", action="chat", cooldown_seconds=5)
    with pytest.raises(ValidationError, match=f"at least {MIN_CHAT_COOLDOWN}"):
        DeckButton(label="Discord", action="chat", message="!discord", cooldown_seconds=0)
    assert DeckButton(label="Discord", action="chat", message="!discord", cooldown_seconds=MIN_CHAT_COOLDOWN)


def test_group_is_lowercased_and_defaults_to_main():
    assert DeckButton(label="x", action="marker", group=" Sounds ").group == "sounds"
    assert DeckButton(label="x", action="marker", group="").group == "main"


def test_list_sounds_only_returns_sound_files(overlay_dir: Path, tmp_path: Path):
    assert list_sounds(overlay_dir / "sounds") == ["airhorn.mp3", "Ding.WAV"]
    assert list_sounds(tmp_path / "missing") == []


# ----- API ---------------------------------------------------------------------


def test_state_lists_buttons_sounds_and_actions(client: TestClient):
    r = client.get("/api/deck").json()
    assert r["buttons"] == []
    assert r["sounds"] == ["airhorn.mp3", "Ding.WAV"]
    assert {a["id"] for a in r["actions"]} >= {"sound", "chat", "obs_scene", "marker"}


def test_buttons_save_in_order_and_survive_a_reload(client: TestClient):
    _save(client, {"label": "Horn", "action": "sound", "target": "airhorn.mp3"},
          {"label": "Mark", "action": "marker", "group": "tools"})
    buttons = client.get("/api/deck").json()["buttons"]
    assert [b["label"] for b in buttons] == ["Horn", "Mark"]
    assert buttons[0]["id"] and buttons[1]["group"] == "tools"


def test_invalid_button_is_refused_with_field_errors(client: TestClient):
    r = client.put("/api/deck", json={"buttons": [{"label": "", "action": "marker"}]})
    assert r.status_code == 422
    assert any("label" in k for k in r.json()["errors"])


def test_pressing_a_sound_reaches_the_overlay(client: TestClient):
    button = _save(client, {"label": "Horn", "action": "sound", "target": "airhorn.mp3", "volume": 0.5})["buttons"][0]
    with client.websocket_connect("/ws/overlay", headers=WS_HEADERS) as ws:
        assert ws.receive_json()["type"] == "hello"
        r = client.post(f"/api/deck/{button['id']}/press")
        assert r.status_code == 200 and r.json()["detail"] == "Played airhorn.mp3"
        message = ws.receive_json()
    assert message["type"] == "sound"
    assert message["data"]["url"] == "/overlay/sounds/airhorn.mp3"
    assert message["data"]["volume"] == 0.5


def test_sound_file_that_was_removed_gives_a_clear_error(client: TestClient, overlay_dir: Path):
    button = _save(client, {"label": "Horn", "action": "sound", "target": "airhorn.mp3"})["buttons"][0]
    (overlay_dir / "sounds" / "airhorn.mp3").unlink()
    r = client.post(f"/api/deck/{button['id']}/press")
    assert r.status_code == 404 and "airhorn.mp3" in r.json()["detail"]


def test_cooldown_ignores_a_quick_second_tap(client: TestClient):
    button = _save(client, {"label": "Mark", "action": "marker", "cooldown_seconds": 60})["buttons"][0]
    assert client.post(f"/api/deck/{button['id']}/press").status_code == 200
    r = client.post(f"/api/deck/{button['id']}/press")
    assert r.status_code == 429


def test_marker_button_marks_with_its_label(client: TestClient):
    button = _save(client, {"label": "Clip this", "action": "marker"})["buttons"][0]
    r = client.post(f"/api/deck/{button['id']}/press")
    assert r.status_code == 200 and r.json()["detail"] == "Marked: Clip this"


def test_obs_button_without_obs_reports_the_problem(client: TestClient):
    button = _save(client, {"label": "BRB", "action": "obs_scene", "target": "brb"})["buttons"][0]
    r = client.post(f"/api/deck/{button['id']}/press")
    assert r.status_code >= 400 and r.json()["detail"]


def test_unknown_button_is_404(client: TestClient):
    assert client.post("/api/deck/nope/press").status_code == 404


def test_actions_page_is_served(client: TestClient):
    assert client.get("/tp/actions").status_code == 200
