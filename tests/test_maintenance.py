import os
import sqlite3
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import BASE_URL, LOCAL
from stream_hub.app import create_app
from stream_hub.config import Bootstrap
from stream_hub.maintenance import BEFORE_RESTORE_NAME, RESTORE_MARKER, Maintenance
from stream_hub.models import EventKind, HubEvent, Platform, User, utcnow
from stream_hub.secret_store import MemorySecretStore


@pytest.fixture(autouse=True)
def no_automatic_backups(monkeypatch: pytest.MonkeyPatch) -> None:
    """The weekly backup runs as the app starts, in the background; keep it out of these tests."""

    async def skip(self: Maintenance) -> None:
        return None

    monkeypatch.setattr(Maintenance, "maybe_auto_backup", skip)


def follow(name: str, days_ago: float = 0) -> HubEvent:
    return HubEvent(
        ts=utcnow() - timedelta(days=days_ago), platform=Platform.TWITCH, kind=EventKind.FOLLOW,
        user=User(id=name, login=name, display_name=name, platform=Platform.TWITCH),
    )


def open_client(bootstrap: Bootstrap) -> TestClient:
    return TestClient(create_app(bootstrap, secrets=MemorySecretStore()), base_url=BASE_URL, client=LOCAL)


def followers(c: TestClient) -> list[str]:
    return sorted(i["user"]["login"] for i in c.get("/api/feed").json() if i["kind"] == "follow")


def publish(c: TestClient, event: HubEvent) -> None:
    hub = c.app.state.hub  # type: ignore[attr-defined]
    c.portal.call(hub.bus.publish, event)  # type: ignore[union-attr]


def test_retention_setting_purges_old_rows_right_away(client: TestClient):
    publish(client, follow("old", days_ago=40))
    publish(client, follow("new", days_ago=1))
    assert followers(client) == ["new", "old"]
    assert client.put("/api/settings/data", json={"retention_days": 30}).status_code == 200
    assert followers(client) == ["new"]


def test_backups_beyond_the_keep_count_are_deleted(client: TestClient, bootstrap: Bootstrap):
    client.put("/api/settings/data", json={"backup_keep": 3})
    bootstrap.backup_dir.mkdir(parents=True)
    now = time.time()
    for i in range(5):
        old = bootstrap.backup_dir / f"stream-hub-2026010{i}-000000.db"
        old.write_bytes(b"x")
        os.utime(old, (now - 86400 * (10 - i), now - 86400 * (10 - i)))
    other = bootstrap.backup_dir / "notes.txt"  # not a backup: left alone
    other.write_text("keep me")

    r = client.post("/api/data/backup")
    assert r.status_code == 200
    names = [b["name"] for b in client.get("/api/data").json()["backups"]]
    assert len(names) == 3 and names[0] == r.json()["name"]
    assert names[1:] == ["stream-hub-20260104-000000.db", "stream-hub-20260103-000000.db"]
    assert other.exists()


def test_restore_replaces_the_database_on_the_next_start(bootstrap: Bootstrap):
    with open_client(bootstrap) as c:
        publish(c, follow("before"))
        c.put("/api/settings/chat", json={"feed_history": 100})
        name = c.post("/api/data/backup").json()["name"]
        publish(c, follow("after"))
        c.put("/api/settings/chat", json={"feed_history": 200})

        assert c.post("/api/data/restore", json={"name": "nope.db"}).status_code == 422
        assert c.post("/api/data/restore", json={"name": f"../backups/{name}"}).status_code == 422
        r = c.post("/api/data/restore", json={"name": name})
        assert r.status_code == 200 and r.json()["pending_restore"]["name"] == name
        assert c.get("/api/data").json()["pending_restore"]["name"] == name
        assert followers(c) == ["after", "before"]  # nothing changes until the restart

    with open_client(bootstrap) as c:
        assert followers(c) == ["before"]
        assert c.get("/api/settings/chat").json()["values"]["feed_history"] == 100  # settings come back too
        info = c.get("/api/data").json()
        assert info["restored"]["ok"] and info["restored"]["name"] == name
        assert info["pending_restore"] is None
    assert not (bootstrap.data_dir / RESTORE_MARKER).exists()
    # The database from before the restore is kept, and isn't counted as a backup.
    with sqlite3.connect(bootstrap.backup_dir / BEFORE_RESTORE_NAME) as before:
        assert before.execute("SELECT COUNT(*) FROM events WHERE kind = 'follow'").fetchone()[0] == 2

    with open_client(bootstrap) as c:  # one restore per request
        assert c.get("/api/data").json()["restored"] is None
        assert followers(c) == ["before"]


def test_cancel_restore(bootstrap: Bootstrap):
    with open_client(bootstrap) as c:
        publish(c, follow("before"))
        name = c.post("/api/data/backup").json()["name"]
        publish(c, follow("after"))
        c.post("/api/data/restore", json={"name": name})
        assert c.delete("/api/data/restore").json() == {"pending_restore": None}
    with open_client(bootstrap) as c:
        assert followers(c) == ["after", "before"]


def test_damaged_or_foreign_backups_are_refused(client: TestClient, bootstrap: Bootstrap):
    bootstrap.backup_dir.mkdir(parents=True)
    (bootstrap.backup_dir / "stream-hub-20260101-000000.db").write_bytes(b"not a database at all" * 100)
    with sqlite3.connect(bootstrap.backup_dir / "stream-hub-20260102-000000.db") as other:
        other.execute("CREATE TABLE things (id INTEGER)")
    r = client.post("/api/data/restore", json={"name": "stream-hub-20260101-000000.db"})
    assert r.status_code == 422 and "isn't a database" in r.json()["detail"]
    r = client.post("/api/data/restore", json={"name": "stream-hub-20260102-000000.db"})
    assert r.status_code == 422 and "isn't a Stream Hub database" in r.json()["detail"]
    assert client.get("/api/data").json()["pending_restore"] is None


def test_a_backup_that_vanished_is_skipped(bootstrap: Bootstrap):
    with open_client(bootstrap) as c:
        publish(c, follow("kept"))
        name = c.post("/api/data/backup").json()["name"]
        c.post("/api/data/restore", json={"name": name})
    (bootstrap.backup_dir / name).unlink()
    with open_client(bootstrap) as c:
        restored = c.get("/api/data").json()["restored"]
        assert restored["ok"] is False and "gone" in restored["detail"]
        assert followers(c) == ["kept"]


def test_the_pending_backup_is_not_pruned(client: TestClient, bootstrap: Bootstrap):
    client.put("/api/settings/data", json={"backup_keep": 1})
    name = client.post("/api/data/backup").json()["name"]
    client.post("/api/data/restore", json={"name": name})
    target = bootstrap.backup_dir / name
    old = time.time() - 3600
    os.utime(target, (old, old))
    newer = bootstrap.backup_dir / "stream-hub-29990101-000000.db"
    newer.write_bytes(b"x")  # newer, and the keep count is 1
    client.app.state.hub.maintenance._prune()  # type: ignore[attr-defined]
    assert target.exists() and newer.exists()


def test_restore_and_folder_are_local_only(bootstrap: Bootstrap):
    app = create_app(bootstrap, secrets=MemorySecretStore())
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        c.put("/api/settings/server", json={"lan_dashboard": True})
    with TestClient(app, base_url="http://192.168.1.10:3000", client=("192.168.1.50", 5000)) as lan:
        app.state.hub.lan_token = "t0ken"
        assert lan.get("/api/data?token=t0ken").status_code == 200
        assert lan.post("/api/data/restore?token=t0ken", json={"name": "x"}).status_code == 403
        assert lan.delete("/api/data/restore?token=t0ken").status_code == 403
        assert lan.post("/api/data/backups/open?token=t0ken").status_code == 403
