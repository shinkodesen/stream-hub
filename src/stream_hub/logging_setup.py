"""Logging: console plus a rotating file in the data folder."""

from __future__ import annotations

import logging
import sys
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE = "stream-hub.log"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_configured = False


def setup_logging(log_dir: Path, level: str = "INFO") -> None:
    global _configured
    root = logging.getLogger()
    if not _configured:
        log_dir.mkdir(parents=True, exist_ok=True)
        formatter = logging.Formatter(_FORMAT)
        file_handler = RotatingFileHandler(
            log_dir / LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
        if sys.stderr is not None:  # pythonw.exe (Start with Windows) has no console
            console = logging.StreamHandler()
            console.setFormatter(formatter)
            root.addHandler(console)
        # Access logs are noise for a local dashboard.
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
        _configured = True
    set_level(level)


def set_level(level: str) -> None:
    logging.getLogger().setLevel(level.upper() if level.upper() in LOG_LEVELS else "INFO")


def tail(log_dir: Path, lines: int = 200) -> list[str]:
    path = log_dir / LOG_FILE
    if not path.exists():
        return []
    with path.open(encoding="utf-8", errors="replace") as fh:
        return [line.rstrip("\n") for line in deque(fh, maxlen=max(1, min(lines, 2000)))]
