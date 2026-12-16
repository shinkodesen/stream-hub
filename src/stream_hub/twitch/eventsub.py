"""Twitch chat and events over an EventSub WebSocket.

Flow: connect, read the welcome (session id), create subscriptions through
Helix within 10 seconds, check whether the channel is live, then process
notifications. Twitch sends keepalives; silence past the keepalive timeout
means the connection is dead. ``session_reconnect`` hands over to a new URL
that keeps the subscriptions: the new socket is opened before the old one
closes.

``channel.chat.notification`` is subscribed only for notices that don't have
their own subscription (watch streaks, announcements and the like): subs,
gifts and raids already arrive as their own events, so those notices, and
their shared-chat copies, are ignored.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from ..bus import EventBus
from ..connectors import AuthError, Connector
from ..models import EventKind, HubEvent, Platform, User, utcnow
from ..settings import SettingsService
from ..status import StatusRegistry
from .auth import TwitchAuth
from .badges import REFRESH_SECONDS as BADGE_REFRESH_SECONDS
from .badges import TwitchBadges
from .bttv import REFRESH_SECONDS, BttvEmotes

EVENTSUB_URL = "wss://eventsub.wss.twitch.tv/ws"
EMOTE_URL = "https://static-cdn.jtvnw.net/emoticons/v2/{id}/default/dark/1.0"
KEEPALIVE_GRACE_SECONDS = 10


# (type, version, condition key for the channel, what the user would miss)
def subscriptions_for(user_id: str) -> list[tuple[str, str, dict[str, str], str]]:
    me = {"broadcaster_user_id": user_id}
    return [
        ("channel.chat.message", "1", {**me, "user_id": user_id}, "chat"),
        ("channel.chat.notification", "1", {**me, "user_id": user_id}, "chat notices"),
        ("channel.chat.message_delete", "1", {**me, "user_id": user_id}, "deleted messages"),
        ("channel.chat.clear_user_messages", "1", {**me, "user_id": user_id}, "timeouts and bans"),
        ("channel.chat.clear", "1", {**me, "user_id": user_id}, "chat clears"),
        ("channel.follow", "2", {**me, "moderator_user_id": user_id}, "follows"),
        ("channel.subscribe", "1", me, "subs"),
        ("channel.subscription.message", "1", me, "resubs"),
        ("channel.subscription.gift", "1", me, "gift subs"),
        ("channel.cheer", "1", me, "cheers"),
        ("channel.raid", "1", {"to_broadcaster_user_id": user_id}, "raids"),
        ("channel.channel_points_custom_reward_redemption.add", "1", me, "redemptions"),
        ("stream.online", "1", me, "going live"),
        ("stream.offline", "1", me, "going offline"),
    ]


def _plural(n: Any, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _tier(value: Any) -> str:
    try:
        return f"Tier {int(value) // 1000}"
    except (TypeError, ValueError):
        return "Tier 1"


def notice_summary(notice: str, d: dict[str, Any]) -> str | None:
    """What a chat notice says, after the user's name. None for notices we don't show."""
    if notice == "watch_streak":
        text = f"is on a {d.get('streak_count') or '?'}-stream watch streak"
        if d.get("channel_points_awarded"):
            text += f" (+{d['channel_points_awarded']} points)"
        return text
    if notice == "announcement":
        return "made an announcement"
    if notice == "bits_badge_tier":
        return f"earned the {d.get('tier') or '?'} bits badge"
    if notice == "charity_donation":
        amount = d.get("amount") or {}
        try:
            value = int(amount.get("value") or 0) / 10 ** int(amount.get("decimal_places") or 0)
            money = f"{value:,.2f} {amount.get('currency') or ''}".strip()
        except (TypeError, ValueError):
            money = "money"
        return f"donated {money} to {d.get('charity_name') or 'charity'}"
    if notice == "pay_it_forward":
        to = d.get("recipient_user_name")
        return f"paid forward their gift sub{f' to {to}' if to else ''}"
    if notice == "gift_paid_upgrade":
        return "is continuing the gift sub they got"
    if notice == "prime_paid_upgrade":
        return f"upgraded their Prime sub to {_tier(d.get('sub_tier'))}"
    if notice == "modiversary":
        return f"has been a mod for {_plural(d.get('months') or '?', 'month')}"
    if notice == "gifted_drops_summary":
        return f"gifted drops to {_plural(d.get('recipient_count') or '?', 'viewer')}"
    if notice == "unraid":
        return "cancelled the raid"
    return None  # subs, gifts and raids have their own events; shared-chat copies are skipped


def _ts(value: str | None) -> datetime:
    if not value:
        return utcnow()
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _names(csv: str) -> set[str]:
    return {n.strip().lower().lstrip("@") for n in csv.split(",") if n.strip()}


class EventMapper:
    """Turns EventSub notifications into hub events."""

    def __init__(
        self, bot_names: Callable[[], set[str]] = set,
        extra_emotes: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.bot_names = bot_names
        self.extra_emotes = extra_emotes  # e.g. BetterTTV: splits text fragments into emotes

    def user(self, ev: dict[str, Any], prefix: str = "user", **extra: Any) -> User | None:
        user_id = ev.get(f"{prefix}_id")
        if not user_id:
            return None
        login = ev.get(f"{prefix}_login") or ""
        return User(
            id=str(user_id),
            login=login,
            display_name=ev.get(f"{prefix}_name") or login,
            platform=Platform.TWITCH,
            is_bot=login.lower() in self.bot_names(),
            **extra,
        )

    @staticmethod
    def anonymous() -> User:
        return User(id="anonymous", login="anonymous", display_name="Anonymous", platform=Platform.TWITCH)

    def map(self, sub_type: str, ev: dict[str, Any], message_id: str, message_ts: str | None) -> HubEvent | None:
        def event(kind: EventKind, user: User | None, payload: dict[str, Any], ts: str | None = None,
                  id_: str | None = None) -> HubEvent:
            return HubEvent(
                id=id_ or f"twitch-{message_id}", ts=_ts(ts or message_ts), platform=Platform.TWITCH,
                kind=kind, user=user, payload=payload,
            )

        if sub_type == "channel.chat.message":
            return self.chat(ev, message_ts)
        if sub_type == "channel.chat.notification":
            return self.chat_notice(ev, message_ts)
        if sub_type == "channel.chat.message_delete":
            return event(EventKind.CHAT_DELETE, self.user(ev, "target_user"),
                         {"message_id": f"twitch-chat-{ev.get('message_id')}"})
        if sub_type == "channel.chat.clear_user_messages":
            target = ev.get("target_user_id")
            if not target:
                return None
            return event(EventKind.CHAT_CLEAR, self.user(ev, "target_user"), {"user_id": str(target)})
        if sub_type == "channel.chat.clear":
            return event(EventKind.CHAT_CLEAR, None, {})
        if sub_type == "channel.follow":
            return event(EventKind.FOLLOW, self.user(ev), {}, ev.get("followed_at"))
        if sub_type == "channel.subscribe":
            if ev.get("is_gift"):
                return None  # covered by the gift event, which names the gifter
            return event(EventKind.SUBSCRIBE, self.user(ev), {"tier": ev.get("tier"), "gifted": False})
        if sub_type == "channel.subscription.message":
            return event(
                EventKind.RESUB, self.user(ev),
                {
                    "tier": ev.get("tier"),
                    "months": ev.get("cumulative_months"),
                    "streak": ev.get("streak_months"),
                    "message": (ev.get("message") or {}).get("text") or "",
                },
            )
        if sub_type == "channel.subscription.gift":
            anonymous = bool(ev.get("is_anonymous"))
            return event(
                EventKind.GIFT_SUBS, self.anonymous() if anonymous else self.user(ev),
                {"count": ev.get("total") or 1, "tier": ev.get("tier"), "anonymous": anonymous,
                 "cumulative": ev.get("cumulative_total")},
            )
        if sub_type == "channel.cheer":
            anonymous = bool(ev.get("is_anonymous"))
            return event(
                EventKind.CHEER, self.anonymous() if anonymous else self.user(ev),
                {"bits": ev.get("bits") or 0, "message": ev.get("message") or "", "anonymous": anonymous},
            )
        if sub_type == "channel.raid":
            return event(EventKind.RAID, self.user(ev, "from_broadcaster_user"), {"viewers": ev.get("viewers") or 0})
        if sub_type == "channel.channel_points_custom_reward_redemption.add":
            reward = ev.get("reward") or {}
            return event(
                EventKind.REDEMPTION, self.user(ev),
                {"reward": reward.get("title") or "Reward", "cost": reward.get("cost"),
                 "input": ev.get("user_input") or ""},
                ev.get("redeemed_at"), id_=f"twitch-redemption-{ev.get('id') or message_id}",
            )
        if sub_type == "stream.online":
            return stream_state(True, ev.get("started_at"), f"twitch-online-{ev.get('id') or message_id}")
        if sub_type == "stream.offline":
            return stream_state(False, message_ts, f"twitch-{message_id}")
        return None

    def chat_notice(self, ev: dict[str, Any], message_ts: str | None) -> HubEvent | None:
        notice = str(ev.get("notice_type") or "")
        details = ev.get(notice) or {}
        summary = notice_summary(notice, details)
        if summary is None:
            return None
        message = ev.get("message") or {}
        payload: dict[str, Any] = {
            "notice": notice,
            "summary": summary,
            "system_message": ev.get("system_message") or "",
            "message": message.get("text") or "",
            "details": details,
        }
        fragments = self._fragments(message)
        if any(f["type"] != "text" for f in fragments):
            payload["fragments"] = fragments
        anonymous = bool(ev.get("chatter_is_anonymous"))
        user = self.anonymous() if anonymous else self.user(ev, "chatter_user", color=ev.get("color") or None)
        return HubEvent(
            id=f"twitch-notice-{ev.get('message_id')}", ts=_ts(message_ts), platform=Platform.TWITCH,
            kind=EventKind.CHAT_NOTICE, user=user, payload=payload,
        )

    def _fragments(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        fragments: list[dict[str, Any]] = []
        for frag in message.get("fragments") or []:
            kind = frag.get("type")
            if kind == "emote" and frag.get("emote"):
                emote_id = frag["emote"]["id"]
                fragments.append({"type": "emote", "text": frag["text"], "id": emote_id,
                                  "url": EMOTE_URL.format(id=emote_id)})
            elif kind == "mention":
                fragments.append({"type": "mention", "text": frag["text"]})
            elif kind == "cheermote":
                fragments.append({"type": "cheermote", "text": frag["text"],
                                  "bits": (frag.get("cheermote") or {}).get("bits")})
            else:
                fragments.append({"type": "text", "text": frag.get("text", "")})
        if not fragments and message.get("text"):
            fragments = [{"type": "text", "text": message["text"]}]
        if self.extra_emotes is not None:
            fragments = self.extra_emotes(fragments)
        return fragments

    def chat(self, ev: dict[str, Any], message_ts: str | None) -> HubEvent:
        message = ev.get("message") or {}
        fragments = self._fragments(message)
        payload: dict[str, Any] = {"text": message.get("text", "")}
        if any(f["type"] != "text" for f in fragments):
            payload["fragments"] = fragments
        if ev.get("reply"):
            payload["reply_to"] = {
                "user": ev["reply"].get("parent_user_name"),
                "text": ev["reply"].get("parent_message_body"),
            }
        if ev.get("cheer"):
            payload["bits"] = ev["cheer"].get("bits")
        if ev.get("message_type") == "channel_points_highlighted":
            payload["highlighted"] = True
        raw_badges = [b for b in ev.get("badges") or [] if b.get("set_id")]
        user = self.user(
            ev, "chatter_user", color=ev.get("color") or None,
            badges=[b["set_id"] for b in raw_badges],
            badge_ids=[f"{b['set_id']}/{b.get('id') or '1'}" for b in raw_badges],
        )
        return HubEvent(
            id=f"twitch-chat-{ev.get('message_id')}", ts=_ts(message_ts), platform=Platform.TWITCH,
            kind=EventKind.CHAT, user=user, payload=payload,
        )


def stream_state(live: bool, ts: str | None, id_: str, **extra: Any) -> HubEvent:
    return HubEvent(
        id=id_, ts=_ts(ts), platform=Platform.TWITCH, kind=EventKind.STREAM_STATE,
        payload={"live": live, **extra},
    )


class TwitchConnector(Connector):
    name = "twitch"
    watches = ("platforms", "accounts")

    def __init__(
        self, bus: EventBus, status: StatusRegistry, settings: SettingsService, auth: TwitchAuth,
        is_live: Callable[[], bool],
    ) -> None:
        super().__init__(bus, status)
        self.settings = settings
        self.auth = auth
        self.is_live = is_live
        self.url = os.environ.get("STREAM_HUB_TWITCH_EVENTSUB_URL", EVENTSUB_URL)
        self.bttv = BttvEmotes(auth.http)
        self.badges = TwitchBadges(auth)
        self.mapper = EventMapper(lambda: _names(self.settings.chat.bot_names), self._bttv)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self.missing: list[str] = []  # what isn't subscribed, for the status detail
        bus.on_notice("twitch.auth", self._on_auth_changed)
        bus.on_notice("secret.changed", self._on_secret_changed)

    def configured(self) -> str | None:
        if not self.settings.platforms.twitch_enabled:
            return "Turned off in Settings, Platforms"
        if self.auth.credentials() is None:
            return "Add your Twitch app in Settings, Accounts"
        if self.auth.tokens() is None:
            return "Connect your Twitch account in Settings, Accounts"
        return None

    async def _on_secret_changed(self, data: dict[str, Any]) -> None:
        if data.get("name") == "twitch_client_secret":
            self.request_restart()

    async def _on_auth_changed(self, _: dict[str, Any]) -> None:
        # Can fire from inside run() (a rejected refresh disconnects), so restart separately.
        self.request_restart()

    def _bttv(self, fragments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self.bttv.apply(fragments) if self.settings.chat.bttv_emotes else fragments

    async def _keep_bttv_fresh(self, user_id: str) -> None:
        while True:
            await self.bttv.load(user_id)
            await asyncio.sleep(REFRESH_SECONDS)

    async def _keep_badges_fresh(self, user_id: str) -> None:
        while True:
            if await self.badges.load(user_id):
                await self.bus.notify("twitch.badges", {"images": self.badges.images})
            await asyncio.sleep(BADGE_REFRESH_SECONDS)

    # ----- connection -------------------------------------------------------

    async def run(self) -> None:
        _, tokens = self.auth.require()
        ws = await connect(self.url, max_size=2**20)
        bttv = asyncio.create_task(self._keep_bttv_fresh(tokens.user_id), name="twitch-bttv")
        badges = asyncio.create_task(self._keep_badges_fresh(tokens.user_id), name="twitch-badges")
        try:
            welcome = await self._read_welcome(ws)
            session = welcome["payload"]["session"]
            keepalive = float(session.get("keepalive_timeout_seconds") or 10)
            await self._subscribe(session["id"], tokens.user_id)
            await self._check_live(tokens.user_id)
            await self.connected(self._detail(tokens.display_name or tokens.login))
            await self._process(ws, keepalive)
        finally:
            for task in (bttv, badges):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            with contextlib.suppress(Exception):
                await ws.close()

    async def _read_welcome(self, ws: ClientConnection) -> dict[str, Any]:
        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
        if msg.get("metadata", {}).get("message_type") != "session_welcome":
            raise ConnectionError("Twitch didn't send a welcome message")
        return msg  # type: ignore[no-any-return]

    def _detail(self, name: str) -> str:
        detail = f"Connected as {name}"
        if self.missing:
            detail += f". Not receiving: {', '.join(self.missing)}"
        return detail

    async def _subscribe(self, session_id: str, user_id: str) -> None:
        self.missing = []
        for sub_type, version, condition, label in subscriptions_for(user_id):
            resp = await self.auth.helix(
                "POST", "/eventsub/subscriptions",
                json={"type": sub_type, "version": version, "condition": condition,
                      "transport": {"method": "websocket", "session_id": session_id}},
            )
            if resp.status_code in (202, 409):  # 409: already exists on this session
                continue
            if resp.status_code == 401:
                raise AuthError("Twitch rejected the sign-in. Connect Twitch again.")
            self.log.warning("Couldn't subscribe to %s: %s %s", sub_type, resp.status_code, resp.text[:200])
            if sub_type == "channel.chat.message":
                raise AuthError("Twitch won't share your chat. Connect Twitch again to grant chat access.")
            self.missing.append(label)

    async def _check_live(self, user_id: str) -> None:
        """Report the current live state. This also confirms a session resumed after a restart."""
        try:
            resp = await self.auth.helix("GET", "/streams", params={"user_id": user_id, "type": "live"})
            resp.raise_for_status()
            data = resp.json().get("data") or []
        except httpx.HTTPError as exc:
            self.log.warning("Couldn't check whether the channel is live: %s", exc)
            return
        if data:
            stream = data[0]
            await self.bus.publish(stream_state(True, stream.get("started_at"), f"twitch-online-{stream.get('id')}"))
        elif self.is_live():
            # Live as far as we know (e.g. resumed after a restart) but not any more.
            await self.bus.publish(
                stream_state(False, None, f"twitch-offline-check-{utcnow().timestamp()}", reason="not_live_on_connect")
            )

    async def _process(self, ws: ClientConnection, keepalive: float) -> None:
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=keepalive + KEEPALIVE_GRACE_SECONDS)
            except TimeoutError:
                raise ConnectionError("Twitch stopped sending keepalives") from None
            except ConnectionClosed as exc:
                raise ConnectionError(f"Twitch closed the connection ({exc.rcvd.code if exc.rcvd else 'no code'})") from None
            msg = json.loads(raw)
            meta, payload = msg.get("metadata", {}), msg.get("payload", {})
            kind = meta.get("message_type")
            if kind == "notification":
                await self._notification(meta, payload)
            elif kind == "session_reconnect":
                ws = await self._reconnect(ws, payload["session"]["reconnect_url"])
            elif kind == "revocation":
                sub = payload.get("subscription", {})
                self.log.warning("Twitch revoked %s: %s", sub.get("type"), sub.get("status"))
                if sub.get("status") == "authorization_revoked":
                    raise AuthError("Stream Hub's access was removed on Twitch. Connect Twitch again.")

    async def _reconnect(self, old: ClientConnection, url: str) -> ClientConnection:
        self.log.info("Twitch asked to reconnect; switching connections")
        new = await connect(url, max_size=2**20)
        try:
            await self._read_welcome(new)
        except BaseException:
            await new.close()
            raise
        await old.close()
        return new

    async def _notification(self, meta: dict[str, Any], payload: dict[str, Any]) -> None:
        message_id = meta.get("message_id", "")
        if message_id in self._seen:
            return  # Twitch may redeliver
        self._seen[message_id] = None
        if len(self._seen) > 2000:
            self._seen.popitem(last=False)
        sub_type = payload.get("subscription", {}).get("type", "")
        try:
            event = self.mapper.map(sub_type, payload.get("event") or {}, message_id, meta.get("message_timestamp"))
        except Exception:
            self.log.exception("Couldn't read a %s notification", sub_type)
            return
        if event is not None:
            await self.bus.publish(event)
