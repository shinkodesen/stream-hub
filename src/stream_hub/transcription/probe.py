"""Short-lived helper process for the settings page: list microphones or check the GPU.

``python -m stream_hub.transcription.probe devices|gpu`` prints one JSON
object. It runs separately so the hub never loads PortAudio or CUDA, and
the device list is fresh each time. The hub side (``run_probe``) is bounded
by a timeout.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from typing import Any

from . import INSTALL_COMMAND, missing_modules

DEVICES_TIMEOUT = 20.0
GPU_TIMEOUT = 60.0


async def run_probe(kind: str, timeout: float) -> dict[str, Any]:
    """Run the probe in a subprocess. Errors come back as {"error": ...}."""
    missing = missing_modules()
    if missing:
        return {"installed": False, "error": f"Transcription isn't installed. Run: {INSTALL_COMMAND}"}

    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "stream_hub.transcription.probe", kind],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    try:
        result = await asyncio.to_thread(run)
    except subprocess.TimeoutExpired:
        return {"installed": True, "error": f"The check took longer than {int(timeout)} seconds"}
    except OSError as exc:
        return {"installed": True, "error": f"Couldn't run the check: {exc}"}
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    try:
        data = json.loads(lines[-1])
    except (IndexError, json.JSONDecodeError):
        tail = result.stderr.strip().splitlines()[-1:] or ["no output"]
        return {"installed": True, "error": f"The check failed: {tail[0]}"}
    return {"installed": True, **data}


def main(kind: str) -> dict[str, Any]:
    if kind == "devices":
        from .audio import list_input_devices

        try:
            return {"devices": list_input_devices()}
        except Exception as exc:  # noqa: BLE001
            return {"devices": [], "error": f"Couldn't list audio devices: {exc}"}
    if kind == "gpu":
        from .gpu import gpu_check

        return {"gpu": gpu_check()}
    return {"error": f"Unknown check {kind!r}"}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1] if len(sys.argv) > 1 else "")))
