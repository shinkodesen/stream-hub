"""Bootstrap configuration: the few values needed before the settings page can load.

Stored in ``stream-hub.toml`` (path overridable with the STREAM_HUB_CONFIG env var).
Everything else lives in the SQLite settings table and is edited on the settings page.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_CONFIG_NAME = "stream-hub.toml"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3000
# The repo's overlay/ folder (src/stream_hub/config.py -> repo root).
DEFAULT_OVERLAY_DIR = Path(__file__).resolve().parents[2] / "overlay"


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "StreamHub"


@dataclass
class Bootstrap:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    data_dir: Path = field(default_factory=default_data_dir)
    path: Path | None = None
    # OBS overlay files served at /overlay/. None means the repo's overlay/ folder.
    overlay_dir: Path | None = None

    @property
    def overlay_path(self) -> Path:
        return self.overlay_dir or DEFAULT_OVERLAY_DIR

    @property
    def db_path(self) -> Path:
        return self.data_dir / "stream-hub.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"


def config_path() -> Path:
    return Path(os.environ.get("STREAM_HUB_CONFIG", DEFAULT_CONFIG_NAME)).resolve()


def load_bootstrap(path: Path | None = None) -> Bootstrap:
    path = path or config_path()
    if not path.exists():
        bootstrap = Bootstrap(path=path)
        save_bootstrap(bootstrap)
        log.info("Created %s", path)
        return bootstrap

    # utf-8-sig: Notepad and PowerShell can save the file with a byte-order mark.
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    server = data.get("server", {})
    storage = data.get("storage", {})
    data_dir = storage.get("data_dir")
    overlay_dir = data.get("overlay", {}).get("dir")
    return Bootstrap(
        host=str(server.get("host", DEFAULT_HOST)),
        port=int(server.get("port", DEFAULT_PORT)),
        data_dir=Path(data_dir) if data_dir else default_data_dir(),
        path=path,
        overlay_dir=Path(overlay_dir) if overlay_dir else None,
    )


def save_bootstrap(bootstrap: Bootstrap) -> None:
    if bootstrap.path is None:
        return
    # Literal (single-quoted) TOML strings keep Windows backslashes intact.
    text = (
        "# Stream Hub bootstrap config. Most settings live on the settings page.\n"
        "[server]\n"
        f"host = '{bootstrap.host}'\n"
        f"port = {bootstrap.port}\n"
        "\n"
        "[storage]\n"
        f"data_dir = '{bootstrap.data_dir}'\n"
    )
    if bootstrap.overlay_dir is not None:
        text += f"\n[overlay]\ndir = '{bootstrap.overlay_dir}'\n"
    bootstrap.path.parent.mkdir(parents=True, exist_ok=True)
    bootstrap.path.write_text(text, encoding="utf-8")
