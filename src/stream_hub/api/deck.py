"""Deck buttons: list, replace, press, and the sound files they can play.

Buttons live in the ``deck`` settings section; ``PUT /api/deck`` saves the whole
list through ``SettingsService`` (validation, ``settings.changed`` notices and
settings export work as for any other setting). Same access rules as the other
endpoints: open on this PC, LAN only with LAN access on and the token.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from ..commands import CommandError
from ..deck import ACTIONS, MAX_BUTTONS, MIN_CHAT_COOLDOWN, list_sounds, sounds_dir
from ..obs_commands import ObsCommandError
from ..settings import SettingsError
from .routes import get_hub

if TYPE_CHECKING:
    from ..app import Hub

router = APIRouter(prefix="/api/deck", tags=["deck"])


def _state(hub: Hub) -> dict[str, Any]:
    folder = sounds_dir(hub)
    return {
        "buttons": [b.model_dump(mode="json") for b in hub.deck.buttons],
        "sounds": list_sounds(folder),
        "sounds_folder": str(folder),
        "actions": [{"id": k, "label": v} for k, v in ACTIONS.items()],
        "min_chat_cooldown": MIN_CHAT_COOLDOWN,
        "max_buttons": MAX_BUTTONS,
    }


@router.get("")
async def deck_state(hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    return _state(hub)


@router.put("")
async def save_buttons(buttons: list[dict[str, Any]] = Body(..., embed=True), hub: Hub = Depends(get_hub)) -> Any:
    try:
        await hub.settings.update("deck", {"buttons": buttons})
    except SettingsError as exc:
        return JSONResponse({"errors": exc.errors}, status_code=422)
    return _state(hub)


@router.post("/{button_id}/press")
async def press(button_id: str, hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    button = hub.deck.find(button_id)
    if button is None:
        raise HTTPException(404, "Unknown button. Reload the page.")
    try:
        return await hub.deck.press(button)
    except (CommandError, ObsCommandError) as exc:
        raise HTTPException(exc.status, exc.message) from None


@router.post("/sound")
async def play_sound(file: str = Body(..., embed=True), volume: float = Body(1.0, embed=True, ge=0, le=1),
                     hub: Hub = Depends(get_hub)) -> dict[str, Any]:
    """Play a sound from the overlay's sounds folder (the settings page's preview button)."""
    try:
        return {"detail": await hub.deck.play_sound(file, volume)}
    except CommandError as exc:
        raise HTTPException(exc.status, exc.message) from None
