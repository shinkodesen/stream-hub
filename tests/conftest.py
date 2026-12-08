from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stream_hub.app import create_app
from stream_hub.config import Bootstrap
from stream_hub.secret_store import MemorySecretStore
from stream_hub.startup import MemoryStartup

LOCAL = ("127.0.0.1", 50000)
BASE_URL = "http://127.0.0.1:3000"
# Starlette's WebSocket test session always sends "host: testserver"; send a real one.
WS_HEADERS = {"host": "127.0.0.1:3000"}


@pytest.fixture(autouse=True)
def no_real_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never reach the real EventSub server; nothing listens on port 9."""
    monkeypatch.setenv("STREAM_HUB_TWITCH_EVENTSUB_URL", "ws://127.0.0.1:9")
    # Nor a Streamer.bot running on this PC.
    monkeypatch.setenv("STREAM_HUB_STREAMERBOT_URL", "ws://127.0.0.1:9")
    # Nor Google or YouTube. YouTube tests point these back at the real hosts,
    # which their httpx MockTransport fake answers.
    monkeypatch.setenv("STREAM_HUB_GOOGLE_AUTH_URL", "http://127.0.0.1:9/o/oauth2/v2/auth")
    monkeypatch.setenv("STREAM_HUB_GOOGLE_TOKEN_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("STREAM_HUB_YOUTUBE_API_URL", "http://127.0.0.1:9/youtube/v3")
    # Nor BetterTTV.
    monkeypatch.setenv("STREAM_HUB_BTTV_URL", "http://127.0.0.1:9")
    # Nor a real OBS.
    monkeypatch.setenv("STREAM_HUB_OBS_URL", "ws://127.0.0.1:9")
    # Nor a real Touch Portal.
    monkeypatch.setenv("STREAM_HUB_TOUCHPORTAL_ADDR", "127.0.0.1:9")


@pytest.fixture(autouse=True)
def no_real_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never read or write the real Windows Run key: every hub gets an in-memory one."""
    monkeypatch.setattr("stream_hub.startup.default_startup", lambda: MemoryStartup())

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("A test tried to use the real Windows startup list")

    for name in ("get", "set", "remove"):
        monkeypatch.setattr(f"stream_hub.startup.RegistryStartup.{name}", refuse)


@pytest.fixture
def bootstrap(tmp_path: Path) -> Bootstrap:
    return Bootstrap(path=tmp_path / "stream-hub.toml", data_dir=tmp_path / "data")


@pytest.fixture
def secrets() -> MemorySecretStore:
    return MemorySecretStore()


@pytest.fixture
def client(bootstrap: Bootstrap, secrets: MemorySecretStore) -> Iterator[TestClient]:
    app = create_app(bootstrap, secrets=secrets)
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as c:
        yield c


class _BlockedWorker:
    """Stands in for the real transcriber process, which would open the microphone and GPU."""

    def __init__(self, config: object) -> None:
        self.returncode = None
        self.last_stderr: list[str] = []

    async def start(self) -> None:
        raise RuntimeError("The real transcriber is blocked in tests")

    async def messages(self):  # pragma: no cover - start() always fails
        return
        yield

    async def stop(self) -> None:
        pass


@pytest.fixture(autouse=True)
def no_real_transcriber(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("stream_hub.transcription.connector.ProcessWorker", _BlockedWorker)
