"""Twitch chat badge images.

Chat messages name their badges as ``set_id/version`` (``subscriber/12``).
This loads the global and channel badge sets from Helix (no extra scope
needed) so overlays can show the right image. Channel badges win over global
ones with the same name, as on Twitch. If Helix fails, the previous images stay.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .auth import TwitchAuth

log = logging.getLogger(__name__)

REFRESH_SECONDS = 6 * 3600


class TwitchBadges:
    def __init__(self, auth: TwitchAuth) -> None:
        self.auth = auth
        # "set_id/version" -> {"url": 1x, "url2x": 2x, "title": ...}
        self.images: dict[str, dict[str, str]] = {}

    async def load(self, user_id: str) -> bool:
        """Load global then channel badges. Returns True if the images changed."""
        images: dict[str, dict[str, str]] = {}
        try:
            for path, params in (("/chat/badges/global", None), ("/chat/badges", {"broadcaster_id": user_id})):
                resp = await self.auth.helix("GET", path, params=params)
                resp.raise_for_status()
                images.update(_images(resp.json().get("data") or []))
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Couldn't load Twitch badge images: %s", exc)
            return False
        changed = images != self.images
        self.images = images
        log.info("Loaded %d Twitch badge images", len(images))
        return changed


def _images(sets: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for badge_set in sets:
        set_id = badge_set.get("set_id")
        for version in badge_set.get("versions") or []:
            if not set_id or not version.get("id") or not version.get("image_url_1x"):
                continue
            out[f"{set_id}/{version['id']}"] = {
                "url": version["image_url_1x"],
                "url2x": version.get("image_url_2x") or version["image_url_1x"],
                "title": version.get("title") or set_id,
            }
    return out
