"""BetterTTV emotes in Twitch chat.

Twitch's chat events only mark Twitch emotes, so BetterTTV codes arrive as
plain words. This loads the global and channel emote lists from BetterTTV's
public API and turns matching words into emote fragments. If BetterTTV can't
be reached, the words simply stay as text.

``STREAM_HUB_BTTV_URL`` overrides the API base, e.g. for tests.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import httpx

log = logging.getLogger(__name__)

API_URL = "https://api.betterttv.net/3"
CDN_URL = "https://cdn.betterttv.net/emote/{id}/1x"
REFRESH_SECONDS = 3600

_WORDS = re.compile(r"(\s+)")


def api_base() -> str:
    return os.environ.get("STREAM_HUB_BTTV_URL", API_URL).rstrip("/")


class BttvEmotes:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http
        self.emotes: dict[str, str] = {}  # code -> emote id
        self.user_id: str | None = None

    async def load(self, user_id: str) -> None:
        """Load global and channel emotes. Keeps the previous list if BetterTTV fails."""
        emotes: dict[str, str] = {}
        try:
            glob = await self.http.get(f"{api_base()}/cached/emotes/global", timeout=10)
            glob.raise_for_status()
            emotes.update(_codes(glob.json()))
            chan = await self.http.get(f"{api_base()}/cached/users/twitch/{user_id}", timeout=10)
            if chan.status_code != 404:  # 404: the channel has no BetterTTV account
                chan.raise_for_status()
                body = chan.json()
                emotes.update(_codes(body.get("sharedEmotes") or []))
                emotes.update(_codes(body.get("channelEmotes") or []))  # channel's own win on clashes
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Couldn't load BetterTTV emotes: %s", exc)
            return
        self.emotes, self.user_id = emotes, user_id
        log.info("Loaded %d BetterTTV emotes", len(emotes))

    def apply(self, fragments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Split text fragments so BetterTTV codes become emote fragments."""
        if not self.emotes:
            return fragments
        out: list[dict[str, Any]] = []
        for frag in fragments:
            if frag["type"] != "text":
                out.append(frag)
                continue
            buffer = ""
            for part in _WORDS.split(frag["text"]):
                emote_id = self.emotes.get(part)
                if emote_id is None:
                    buffer += part
                    continue
                if buffer:
                    out.append({"type": "text", "text": buffer})
                    buffer = ""
                out.append({"type": "emote", "text": part, "id": emote_id, "source": "bttv",
                            "url": CDN_URL.format(id=emote_id)})
            if buffer:
                out.append({"type": "text", "text": buffer})
        return out


def _codes(items: list[dict[str, Any]]) -> dict[str, str]:
    return {e["code"]: e["id"] for e in items if e.get("code") and e.get("id")}
