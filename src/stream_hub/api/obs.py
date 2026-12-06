"""OBS state and controls.

The dashboard uses these, and Touch Portal's HTTP action can too
(e.g. ``POST /api/obs/scene {"scene": "Game"}``). They're thin wrappers
around ``ObsCommands``, which the Touch Portal plugin calls directly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends

from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api/obs", tags=["obs"])


@router.get("")
async def obs_state(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return {**hub.obs.snapshot(), "url": hub.obs.url}


@router.post("/reconnect")
async def obs_reconnect(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Try connecting now instead of waiting for the next check."""
    await hub.obs.restart()
    return {"ok": True}
