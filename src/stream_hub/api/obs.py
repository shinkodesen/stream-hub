"""OBS state and controls.

The dashboard uses these, and Touch Portal's HTTP action can too
(e.g. ``POST /api/obs/scene {"scene": "Game"}``). They're thin wrappers
around ``ObsCommands``, which the Touch Portal plugin calls directly.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..obs_commands import ObsCommandError, OutputAction, SceneTarget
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


# ----- commands --------------------------------------------------------------


class SceneBody(BaseModel):
    scene: str = Field(..., max_length=256)
    target: SceneTarget = "program"


class SourceBody(BaseModel):
    source: str = Field(..., max_length=256)
    scene: str | None = Field(None, max_length=256, description="Defaults to the current program scene")
    visible: bool | None = Field(None, description="Leave out to toggle")


class MuteBody(BaseModel):
    input: str | None = Field(None, max_length=256, description="Defaults to the mic source from Settings, OBS")
    muted: bool | None = Field(None, description="Leave out to toggle")


class VolumeBody(BaseModel):
    input: str | None = Field(None, max_length=256, description="Defaults to the mic source from Settings, OBS")
    mul: float | None = Field(None, ge=0, le=20, description="Volume multiplier, 1 = 0 dB")
    db: float | None = Field(None, ge=-100, le=26, description="Volume in dB")


class OutputBody(BaseModel):
    action: OutputAction = "toggle"


class TransitionBody(BaseModel):
    scene: str | None = Field(None, max_length=256, description="Put this scene in preview first")


async def _run(coro: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return {"ok": True, **await coro}
    except ObsCommandError as exc:
        raise HTTPException(exc.status, exc.message) from None


@router.post("/scene")
async def obs_scene(body: SceneBody, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.set_scene(body.scene, body.target))


@router.post("/source")
async def obs_source(body: SourceBody, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.set_source_visible(body.source, body.scene, body.visible))


@router.post("/mute")
async def obs_mute(body: MuteBody | None = None, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    body = body or MuteBody()
    return await _run(hub.obs_commands.set_mute(body.input, body.muted))


@router.post("/volume")
async def obs_volume(body: VolumeBody, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.set_volume(body.input, mul=body.mul, db=body.db))


@router.post("/stream")
async def obs_stream(body: OutputBody | None = None, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.stream((body or OutputBody()).action))


@router.post("/record")
async def obs_record(body: OutputBody | None = None, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.record((body or OutputBody()).action))


@router.post("/replay/save")
async def obs_replay_save(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.save_replay())


@router.post("/studio/transition")
async def obs_studio_transition(body: TransitionBody | None = None, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.obs_commands.studio_transition((body or TransitionBody()).scene))
