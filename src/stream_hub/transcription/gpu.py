"""GPU check: is there a CUDA device faster-whisper can use, and how much memory is free.

The CUDA libraries come from pip (nvidia-cublas-cu12, nvidia-cudnn-cu12).
On Windows their DLLs live in site-packages/nvidia/*/bin, which has to be
added to the DLL search path before ctranslate2 loads.

Runs in the worker process or the probe subprocess, never in the hub.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_added = False


def add_cuda_dll_dirs() -> list[str]:
    global _added
    found: list[str] = []
    for sub in ("cublas", "cudnn", "cuda_runtime", "cuda_nvrtc"):
        try:
            spec = importlib.util.find_spec(f"nvidia.{sub}")
        except (ImportError, ValueError):
            spec = None
        if spec is None or not spec.submodule_search_locations:
            continue
        for base in spec.submodule_search_locations:
            for name in ("bin", "lib"):
                d = Path(base) / name
                if d.is_dir():
                    found.append(str(d))
    if found and not _added:
        _added = True
        os.environ["PATH"] = os.pathsep.join([*found, os.environ.get("PATH", "")])
        if sys.platform == "win32":
            for d in found:
                try:
                    os.add_dll_directory(d)
                except OSError:
                    pass
    return found


def _nvidia_smi() -> dict[str, Any]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.free,driver_version", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    line = out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else ""
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 4:
        return {}
    try:
        return {"name": parts[0], "vram_total_mb": int(float(parts[1])), "vram_free_mb": int(float(parts[2])),
                "driver": parts[3]}
    except ValueError:
        return {"name": parts[0]}


def gpu_check() -> dict[str, Any]:
    """{cuda_devices, name, vram_total_mb, vram_free_mb, driver, cuda_libraries, error}"""
    result: dict[str, Any] = {"cuda_devices": 0, "name": None, "vram_total_mb": None, "vram_free_mb": None,
                              "driver": None, "cuda_libraries": bool(add_cuda_dll_dirs()), "error": None}
    result.update(_nvidia_smi())
    try:
        import ctranslate2

        result["cuda_devices"] = int(ctranslate2.get_cuda_device_count())
    except Exception as exc:  # noqa: BLE001 - report rather than crash
        result["error"] = f"CUDA check failed: {exc}"
    if not result["cuda_devices"] and not result["error"]:
        result["error"] = (
            "No CUDA device found. Check that the NVIDIA driver is installed and up to date."
            if result["name"] is None else "The NVIDIA GPU was found but CUDA can't use it. Update the NVIDIA driver."
        )
    return result
