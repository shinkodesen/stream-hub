"""OAuth sign-in routes. Only the streaming PC can connect or disconnect accounts.

The redirect URI registered with Twitch is ``http://localhost:{port}/auth/twitch/callback``,
so the callback always arrives on loopback.
"""

from __future__ import annotations

import html
import logging
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from ..connectors import AuthError
from .routes import get_hub, require_local

if TYPE_CHECKING:
    from ..app import Hub

log = logging.getLogger(__name__)

router = APIRouter()

SETTINGS_PAGE = "/#/settings"
RETURN_PAGES = {"settings": "/#/settings", "wizard": "/#/wizard"}


def _problem_page(message: str, back: str = SETTINGS_PAGE, service: str = "Twitch") -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><meta charset="utf-8"><title>Stream Hub</title>
<body style="font-family:system-ui;background:#111;color:#ddd;padding:3rem;max-width:40rem">
<h1>Couldn't connect {service}</h1><p>{html.escape(message)}</p>
<p><a style="color:#9cf" href="{back}">Back to Stream Hub</a></p></body>""",
        status_code=400,
    )


@router.get("/auth/twitch/start", dependencies=[Depends(require_local)], include_in_schema=False)
async def twitch_start(then: str = "settings", hub: Hub = Depends(get_hub)) -> Any:
    try:
        url = hub.twitch_auth.authorize_url(then if then in RETURN_PAGES else "settings")
        return RedirectResponse(url, status_code=302)
    except AuthError as exc:
        return _problem_page(str(exc))


@router.get("/auth/twitch/callback", dependencies=[Depends(require_local)], include_in_schema=False)
async def twitch_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    hub: Hub = Depends(get_hub),
) -> Any:
    back = RETURN_PAGES[hub.twitch_auth.page_for(state)]
    if error:
        reason = error_description or error
        if error == "access_denied":
            reason = "You cancelled on Twitch, so nothing was connected."
        return _problem_page(reason, back)
    if not code or not state:
        return _problem_page("Twitch didn't send a sign-in code. Click Connect again.", back)
    try:
        await hub.twitch_auth.complete(code, state)
    except AuthError as exc:
        return _problem_page(str(exc), back)
    except httpx.HTTPError as exc:
        log.warning("Twitch sign-in failed: %s", exc)
        return _problem_page(f"Couldn't reach Twitch: {exc}", back)
    return RedirectResponse(back, status_code=302)


@router.get("/api/twitch/auth")
async def twitch_status(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return hub.twitch_auth.status()


@router.post("/api/twitch/disconnect", dependencies=[Depends(require_local)])
async def twitch_disconnect(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    await hub.twitch_auth.disconnect()
    return hub.twitch_auth.status()


# ----- YouTube ---------------------------------------------------------------


@router.get("/auth/youtube/start", dependencies=[Depends(require_local)], include_in_schema=False)
async def youtube_start(then: str = "settings", hub: Hub = Depends(get_hub)) -> Any:
    try:
        url = hub.youtube_auth.authorize_url(then if then in RETURN_PAGES else "settings")
        return RedirectResponse(url, status_code=302)
    except AuthError as exc:
        return _problem_page(str(exc), service="YouTube")


@router.get("/auth/youtube/callback", dependencies=[Depends(require_local)], include_in_schema=False)
async def youtube_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    hub: Hub = Depends(get_hub),
) -> Any:
    back = RETURN_PAGES[hub.youtube_auth.page_for(state)]
    if error:
        reason = f"Google reported: {error}"
        if error == "access_denied":
            reason = "You cancelled on Google, so nothing was connected."
        return _problem_page(reason, back, "YouTube")
    if not code or not state:
        return _problem_page("Google didn't send a sign-in code. Click Connect again.", back, "YouTube")
    try:
        await hub.youtube_auth.complete(code, state)
    except AuthError as exc:
        return _problem_page(str(exc), back, "YouTube")
    except httpx.HTTPError as exc:
        log.warning("YouTube sign-in failed: %s", exc)
        return _problem_page(f"Couldn't reach Google: {exc}", back, "YouTube")
    return RedirectResponse(back, status_code=302)


@router.get("/api/youtube/auth")
async def youtube_auth_status(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return hub.youtube_auth.status()


@router.post("/api/youtube/disconnect", dependencies=[Depends(require_local)])
async def youtube_disconnect(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    await hub.youtube_auth.disconnect()
    return hub.youtube_auth.status()


@router.post("/api/youtube/client-json", dependencies=[Depends(require_local)])
async def youtube_client_json(data: dict[str, Any] = Body(...), hub: Hub = Depends(get_hub)) -> Any:
    """Save the client ID and secret from Google's downloaded client JSON file."""
    try:
        client_id = hub.youtube_auth.save_client_json(data)
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from None
    await hub.settings.update("accounts", {"youtube_client_id": client_id})
    await hub.bus.notify("secret.changed", {"name": "youtube_client_secret"})
    return hub.youtube_auth.status()


@router.get("/api/youtube/status")
async def youtube_status(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Active broadcasts, today's quota use and the session's subscriber change."""
    return await hub.youtube.info()
