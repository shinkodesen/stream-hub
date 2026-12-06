"""Entry point: `uv run stream-hub` (or `python -m stream_hub`)."""

from __future__ import annotations

import argparse
import logging
import os
import threading
import webbrowser

import uvicorn

from .app import create_app
from .config import load_bootstrap
from .db import read_setting_sync
from .logging_setup import setup_logging

log = logging.getLogger("stream_hub")


def main() -> None:
    parser = argparse.ArgumentParser(prog="stream-hub", description="Local streaming companion")
    parser.add_argument("--no-browser", action="store_true", help="don't open the dashboard on start")
    parser.add_argument(
        "--config", metavar="PATH", help="path of stream-hub.toml (default: the one in the current folder)"
    )
    args = parser.parse_args()
    if args.config:
        # Start with Windows runs from another folder, so it passes the config's full path.
        os.environ["STREAM_HUB_CONFIG"] = args.config

    first_run = True
    while True:
        bootstrap = load_bootstrap()
        server_settings = read_setting_sync(bootstrap.db_path, "server") or {}
        setup_logging(bootstrap.log_dir, str(server_settings.get("log_level", "INFO")))

        lan = bool(server_settings.get("lan_dashboard"))
        host = "0.0.0.0" if lan else bootstrap.host
        app = create_app(bootstrap)
        hub = app.state.hub
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=bootstrap.port, log_config=None))
        hub.server = server

        url = f"http://localhost:{bootstrap.port}/"
        log.info("Dashboard: %s%s", url, " (LAN access on)" if lan else "")
        if first_run and not args.no_browser and server_settings.get("open_dashboard_on_start", True):
            threading.Timer(1.5, webbrowser.open, args=(url,)).start()
        first_run = False

        server.run()
        if not hub.restart_requested:
            break
        log.info("Restarting Stream Hub")


if __name__ == "__main__":
    main()
