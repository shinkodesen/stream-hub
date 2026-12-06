"""OAuth sign-in routes. Only the streaming PC can connect or disconnect accounts.

The redirect URI registered with Twitch is ``http://localhost:{port}/auth/twitch/callback``,
so the callback always arrives on loopback.
"""

from __future__ import annotations

import html
import logging
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, RedirectResponse

from ..connectors import AuthError
from .routes import get_hub, require_local

if TYPE_CHECKING:
    from ..app import Hub

log = logging.getLogger(__name__)

router = APIRouter()

SETTINGS_PAGE = "/#/settings"


def _problem_page(message: str) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><meta charset="utf-8"><title>Stream Hub</title>
<body style="font-family:system-ui;background:#111;color:#ddd;padding:3rem;max-width:40rem">
<h1>Couldn't connect Twitch</h1><p>{html.escape(message)}</p>
<p><a style="color:#9cf" href="{SETTINGS_PAGE}">Back to settings</a></p></body>""",
        status_code=400,
    )


@router.get("/auth/twitch/start", dependencies=[Depends(require_local)], include_in_schema=False)
async def twitch_start(hub: Hub = Depends(get_hub)) -> Any:
    try:
        return RedirectResponse(hub.twitch_auth.authorize_url(), status_code=302)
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
    if error:
        reason = error_description or error
        if error == "access_denied":
            reason = "You cancelled on Twitch, so nothing was connected."
        return _problem_page(reason)
    if not code or not state:
        return _problem_page("Twitch didn't send a sign-in code. Click Connect again.")
    try:
        await hub.twitch_auth.complete(code, state)
    except AuthError as exc:
        return _problem_page(str(exc))
    except httpx.HTTPError as exc:
        log.warning("Twitch sign-in failed: %s", exc)
        return _problem_page(f"Couldn't reach Twitch: {exc}")
    return RedirectResponse(SETTINGS_PAGE, status_code=302)


@router.get("/api/twitch/auth")
async def twitch_status(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return hub.twitch_auth.status()


@router.post("/api/twitch/disconnect", dependencies=[Depends(require_local)])
async def twitch_disconnect(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    await hub.twitch_auth.disconnect()
    return hub.twitch_auth.status()
