"""Voice transcription: a worker process (audio capture, VAD, faster-whisper)
supervised by the hub as the "transcription" connector.

The heavy libraries (faster-whisper, sounddevice, numpy, the CUDA wheels) are
an optional extra and only imported inside the worker process, so the hub,
the default install and the tests stay light. Install them with
``uv sync --extra transcription``.
"""

from __future__ import annotations

import importlib.util

INSTALL_COMMAND = "uv sync --extra transcription"
REQUIRED_MODULES = ("faster_whisper", "sounddevice", "numpy")


def missing_modules() -> list[str]:
    """Modules of the transcription extra that aren't installed (checked without importing them)."""
    return [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]


def extra_installed() -> bool:
    return not missing_modules()
