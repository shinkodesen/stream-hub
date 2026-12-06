"""Touch Portal plugin status and download, plus the REST commands its HTTP action can call.

OBS has its own endpoints (``/api/obs/...``) and chat already has
``POST /api/chat/send``. This adds what was missing for deck buttons:
running a Streamer.bot action and marking a timestamp. All of them go through
the normal access rules in ``app.py``: open on this PC, and on the LAN only
with LAN access on and the access token.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..commands import MAX_MARKER_LENGTH, CommandError
from ..touchportal import entry as tp
from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api")


async def _run(coro: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return {"ok": True, **await coro}
    except CommandError as exc:
        raise HTTPException(exc.status, exc.message) from None


# ----- plugin -----------------------------------------------------------------


@router.get("/touchportal", tags=["touchportal"])
async def touchportal_info(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    status = next((s for s in hub.status.snapshot() if s["name"] == "touchportal"), None)
    return {**hub.touchportal.snapshot(), "status": status, "download": "/api/touchportal/plugin.tpp"}


@router.post("/touchportal/reconnect", tags=["touchportal"])
async def touchportal_reconnect(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Connect now (also after Touch Portal stopped the plugin)."""
    await hub.touchportal.restart()
    return {"ok": True}


@router.get("/touchportal/plugin.tpp", tags=["touchportal"])
async def touchportal_plugin() -> Response:
    return Response(
        tp.build_tpp(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{tp.TPP_NAME}"'},
    )


@router.get("/touchportal/entry.tp", tags=["touchportal"])
async def touchportal_entry() -> JSONResponse:
    return JSONResponse(tp.build_entry())


# ----- commands for Touch Portal's HTTP action ------------------------------------


class ActionBody(BaseModel):
    action: str | None = Field(None, max_length=256, description="Action name (case-insensitive)")
    id: str | None = Field(None, max_length=128, description="Action id, instead of the name")
    args: dict[str, Any] = Field(default_factory=dict, description="Arguments the action sees as %name%")


class MarkerBody(BaseModel):
    label: str = Field("", max_length=MAX_MARKER_LENGTH)


@router.post("/streamerbot/action", tags=["streamerbot"])
async def streamerbot_run_action(body: ActionBody, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return await _run(hub.commands.run_action(name=body.action, action_id=body.id, args=body.args))


@router.post("/markers", tags=["timeline"])
async def add_marker(body: MarkerBody | None = None, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Mark this moment. It shows in the feed and on the session timeline."""
    return await _run(hub.commands.mark((body or MarkerBody()).label, source="api"))
