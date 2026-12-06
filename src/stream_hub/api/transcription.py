"""Transcription status, microphone list and GPU check for the settings page and wizard."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends

from ..transcription import INSTALL_COMMAND, missing_modules
from ..transcription import probe
from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api/transcription")


@router.get("")
async def transcription_info(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    missing = missing_modules()
    return {
        "installed": not missing,
        "missing": missing,
        "install_command": INSTALL_COMMAND,
        "enabled": hub.settings.transcription.enabled,
        "running": hub.transcription.info,  # the worker's ready message: model, device, gpu, warning
        "processing": hub.transcription.processing,
    }


@router.get("/devices")
async def list_devices() -> dict[str, Any]:
    """Microphones, as {id, name, hostapi, channels, samplerate, default}. Empty without the extra."""
    result = await probe.run_probe("devices", probe.DEVICES_TIMEOUT)
    result.setdefault("devices", [])
    return result


@router.post("/gpu-check")
async def gpu_check() -> dict[str, Any]:
    return await probe.run_probe("gpu", probe.GPU_TIMEOUT)
