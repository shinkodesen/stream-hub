import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import BASE_URL, LOCAL
from stream_hub import startup
from stream_hub.app import create_app
from stream_hub.config import Bootstrap
from stream_hub.secret_store import MemorySecretStore
from stream_hub.startup import MemoryStartup, RegistryStartup, StartupManager, UnsupportedStartup


def test_command_uses_windowless_python_and_full_config_path(tmp_path: Path):
    scripts = tmp_path / "venv dir" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").write_bytes(b"")
    (scripts / "pythonw.exe").write_bytes(b"")
    config = tmp_path / "my project" / "stream-hub.toml"
    command = startup.launch_command(Bootstrap(path=config), executable=str(scripts / "python.exe"))
    args = subprocess.list2cmdline  # the command is quoted the way Windows parses it
    assert command == args([str(scripts / "pythonw.exe"), "-m", "stream_hub", "--config", str(config)])
    assert f'"{scripts / "pythonw.exe"}"' in command  # spaces are quoted


def test_command_falls_back_to_the_running_python(tmp_path: Path):
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    assert startup.python_for_startup(str(exe)) == exe


def test_manager_enables_disables_and_spots_a_stale_entry(tmp_path: Path):
    entry = MemoryStartup()
    manager = StartupManager(entry, Bootstrap(path=tmp_path / "stream-hub.toml"))
    info = manager.info()
    assert info["supported"] and not info["enabled"] and info["up_to_date"] is None

    info = manager.set_enabled(True)
    assert info["enabled"] and info["up_to_date"] and entry.command == manager.command()

    entry.command = r'"C:\old\pythonw.exe" -m stream_hub'  # the project moved
    assert manager.info()["up_to_date"] is False
    assert manager.set_enabled(True)["up_to_date"] is True  # turning it on again fixes it

    assert manager.set_enabled(False)["enabled"] is False and entry.command is None
    assert manager.set_enabled(False)["enabled"] is False  # removing twice is fine


def test_unsupported_platform():
    manager = StartupManager(UnsupportedStartup(), Bootstrap())
    assert manager.info()["supported"] is False
    with pytest.raises(startup.StartupError):
        manager.set_enabled(True)


def test_tests_never_touch_the_real_registry():
    assert isinstance(startup.default_startup(), MemoryStartup)
    with pytest.raises(AssertionError):
        RegistryStartup().get()
    with pytest.raises(AssertionError):
        RegistryStartup().set("x")


def test_startup_api(client: TestClient):
    hub = client.app.state.hub  # type: ignore[attr-defined]
    assert isinstance(hub.startup.entry, MemoryStartup)
    r = client.get("/api/startup")
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = client.put("/api/startup", json={"enabled": True})
    assert r.status_code == 200 and r.json()["enabled"] and r.json()["up_to_date"]
    assert "--config" in hub.startup.entry.command
    assert client.put("/api/startup", json={"enabled": False}).json()["enabled"] is False
    assert client.put("/api/startup", json={}).status_code == 422


def test_startup_api_is_local_only(bootstrap: Bootstrap):
    entry = MemoryStartup()
    app = create_app(bootstrap, secrets=MemorySecretStore(), startup=entry)
    hub = app.state.hub
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as local:
        local.put("/api/settings/server", json={"lan_dashboard": True})
    # A LAN device with the token can read the status but not change it.
    with TestClient(app, base_url="http://192.168.1.10:3000", client=("192.168.1.50", 5000)) as lan:
        assert hub.lan_active
        hub.lan_token = "t0ken"
        assert lan.get("/api/startup?token=t0ken").status_code == 200
        assert lan.put("/api/startup?token=t0ken", json={"enabled": True}).status_code == 403
    assert entry.command is None


def test_unsupported_api(bootstrap: Bootstrap):
    app = create_app(bootstrap, secrets=MemorySecretStore(), startup=UnsupportedStartup())
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        assert c.get("/api/startup").json()["supported"] is False
        assert c.put("/api/startup", json={"enabled": True}).status_code == 409
        assert c.put("/api/startup", json={"enabled": False}).status_code == 200
