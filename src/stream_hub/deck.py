"""Deck buttons: actions you trigger by hand from the tablet (Touch Portal's /tp/actions page).

A button has a label, a colour, a group (one /tp/actions page shows one group)
and one action. Most actions are the automation rules' own (switch scene, show
or hide a source, mute, run a Streamer.bot action, mark a timestamp, send chat)
and run through the same code. One is new here:

- ``sound``: play a file from the overlay's ``sounds/`` folder. Stream Hub sends
  an ``overlay.sound`` notice, which the overlay WebSocket passes on to the
  sound widget (``/overlay/sound/``), so the sound plays in OBS through that
  browser source and shows in the OBS mixer.

Buttons are stored in the ``deck`` settings section, so they're exported and
backed up with the other settings. A button can't fire again within
``cooldown_seconds`` (double taps, a stuck finger); chat buttons wait at least
``MIN_CHAT_COOLDOWN`` seconds so a tablet can't flood chat.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .automations.rules import Context

if TYPE_CHECKING:
    from .app import Hub

MAX_BUTTONS = 120
MIN_CHAT_COOLDOWN = 3
SOUND_EXTENSIONS = frozenset({".mp3", ".wav", ".ogg", ".m4a", ".webm"})
SOUNDS_FOLDER = "sounds"

DeckAction = Literal["sound", "chat", "sb_action", "obs_scene", "obs_source", "obs_mute", "marker"]

ACTIONS: dict[str, str] = {
    "sound": "Play a sound on stream (overlay)",
    "chat": "Send chat as the bot (Streamer.bot)",
    "sb_action": "Run a Streamer.bot action",
    "obs_scene": "Switch OBS scene",
    "obs_source": "Show, hide or toggle an OBS source",
    "obs_mute": "Mute, unmute or toggle an OBS audio source",
    "marker": "Mark a timestamp",
}


def _new_id() -> str:
    return uuid4().hex[:12]


class DeckButton(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    id: str = Field(default_factory=_new_id, max_length=40)
    label: str = Field(..., max_length=40)
    color: str = Field("#2a2e36", pattern=r"^#[0-9a-fA-F]{6}$")
    group: str = Field("main", max_length=40, description="Which /tp/actions page shows it (?group=)")
    action: DeckAction
    target: str = Field("", max_length=200, description="Sound file, scene, source, audio source or Streamer.bot action")
    scene: str = Field("", max_length=200, description="Scene of the source; empty means the current scene")
    mode: Literal["toggle", "on", "off"] = "toggle"
    message: str = Field("", max_length=500, description="Chat message or marker label")
    chat_target: Literal["live", "twitch", "youtube"] = "live"
    volume: float = Field(1.0, ge=0, le=1, description="Sounds only")
    cooldown_seconds: float = Field(1.0, ge=0, le=3600)

    @field_validator("label", "group", "target", "scene", "message")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("label")
    @classmethod
    def _labelled(cls, value: str) -> str:
        if not value:
            raise ValueError("Give the button a label")
        return value

    @field_validator("group")
    @classmethod
    def _group(cls, value: str) -> str:
        return value.lower() or "main"

    @model_validator(mode="after")
    def _check(self) -> DeckButton:
        needs = {"sound": "sound file", "obs_scene": "scene", "obs_source": "source", "sb_action": "Streamer.bot action"}
        if self.action in needs and not self.target:
            raise ValueError(f"Pick the {needs[self.action]} for this button")
        if self.action == "sound" and ("/" in self.target or "\\" in self.target or self.target.startswith(".")):
            raise ValueError("Pick a sound from the sounds folder")
        if self.action == "chat":
            if not self.message:
                raise ValueError("Type the chat message for this button")
            if self.cooldown_seconds < MIN_CHAT_COOLDOWN:
                raise ValueError(f"Chat buttons need a cooldown of at least {MIN_CHAT_COOLDOWN} seconds")
        return self

    @property
    def name(self) -> str:
        """The automation engine labels markers and Streamer.bot runs with this."""
        return self.label


def sounds_dir(hub: Hub) -> Path:
    return hub.bootstrap.overlay_path / SOUNDS_FOLDER


def list_sounds(folder: Path) -> list[str]:
    """Sound files directly in the folder, sorted by name (no subfolders, so names are safe in URLs)."""
    if not folder.is_dir():
        return []
    return sorted(
        (p.name for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SOUND_EXTENSIONS),
        key=str.lower,
    )


class Deck:
    def __init__(self, hub: Hub, clock: Callable[[], float] = time.monotonic) -> None:
        self.hub = hub
        self.clock = clock
        self._last: dict[str, float] = {}

    @property
    def buttons(self) -> list[DeckButton]:
        return self.hub.settings.deck.buttons

    def find(self, button_id: str) -> DeckButton | None:
        return next((b for b in self.buttons if b.id == button_id), None)

    async def press(self, button: DeckButton) -> dict[str, Any]:
        """Run a button's action now. Raises CommandError (or ObsCommandError) with a message for the tablet."""
        from .commands import CommandError  # here, not at the top: settings imports this module

        now = self.clock()
        last = self._last.get(button.id)
        if last is not None and now - last < button.cooldown_seconds:
            wait = button.cooldown_seconds - (now - last)
            raise CommandError(429, f"Wait {wait:.0f}s" if wait >= 1 else "Just pressed")
        self._last[button.id] = now
        if button.action == "sound":
            return {"detail": await self.play_sound(button.target, button.volume)}
        # Everything else is an automation action: same code, same messages.
        detail = await self.hub.automations._perform(button, Context("deck"))  # type: ignore[arg-type]
        return {"detail": detail}

    async def play_sound(self, file: str, volume: float = 1.0) -> str:
        from .commands import CommandError

        if file not in list_sounds(sounds_dir(self.hub)):
            raise CommandError(404, f'No sound named "{file}" in the overlay\'s sounds folder')
        await self.hub.bus.notify(
            "overlay.sound",
            {"id": uuid4().hex, "file": file, "url": f"/overlay/{SOUNDS_FOLDER}/{file}", "volume": volume},
        )
        return f"Played {file}"
