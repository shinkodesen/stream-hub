"""Session timeline and exports."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from .. import timeline
from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api/sessions")


async def _session(hub: Hub, session_id: int) -> dict[str, Any]:
    session = await hub.db.get_session(session_id)
    if session is None:
        raise HTTPException(404, "Unknown session")
    return session


@router.get("/{session_id}/timeline")
async def session_timeline(session_id: int, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Every item in the session, including low-confidence voice (payload.hidden). The page filters."""
    session = await _session(hub, session_id)
    return {
        "session": session,
        "items": await hub.db.timeline(session_id),
        "defaults": {"time_display": hub.settings.data.time_display, "export_format": hub.settings.data.export_format},
    }


@router.get("/{session_id}/export")
async def export_session(
    session_id: int,
    format: Literal["json", "markdown", "csv"] | None = None,  # noqa: A002 - query parameter name
    time: Literal["wall_clock", "twitch_vod", "youtube_vod"] | None = None,
    q: str = "",
    types: str = Query("chat,events,voice", description="Comma-separated: chat, events, voice"),
    hidden: bool = False,
    hub: Hub = Depends(get_hub),
) -> Response:
    session = await _session(hub, session_id)
    cats = [t for t in (s.strip() for s in types.split(",")) if t in timeline.CATEGORIES]
    items = timeline.filter_items(await hub.db.timeline(session_id), categories=cats, query=q, include_hidden=hidden)
    content, media_type, name = timeline.export(
        session, items, format or hub.settings.data.export_format, time or hub.settings.data.time_display
    )
    return Response(content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})
