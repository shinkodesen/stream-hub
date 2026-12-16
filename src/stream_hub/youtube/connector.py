"""YouTube broadcast watcher and live chat reader (polling, read only).

**Broadcast watcher.** Polls ``liveBroadcasts.list?broadcastStatus=active&mine=true``
(1 unit) every ``youtube_offline_check_seconds`` while nothing is live, and every
5 minutes once live. A chat that ends triggers an immediate check, so going
offline is noticed quickly without frequent polling. The first check after
connecting reports the live state, which confirms a session resumed after a
restart (or ends it if the broadcast finished while Stream Hub was down).

**Several broadcasts.** Every active broadcast is followed, for example Aitum's
horizontal and vertical outputs. A broadcast is *vertical* when its title or the
name of its bound stream key (``liveStreams.list``, 1 unit, looked up once per
broadcast) contains one of the keywords in ``youtube_vertical_keywords``. The
API exposes no reliable orientation: stream keys usually have "variable"
resolution and the broadcast resource has no dimensions. Vertical broadcasts
publish as ``youtube-vertical``; everything else as ``youtube``.

**Chat reader.** One task per broadcast polls ``liveChatMessages.list`` (5 units),
waiting the longer of YouTube's ``pollingIntervalMillis`` and
``youtube_chat_min_seconds``, doubled past the quota warning threshold.
``streamList`` isn't used: it needs a gRPC-style streaming connection.

**Quota.** Nothing is called once the daily budget is used up; the connector
waits for midnight Pacific. While not live, only the broadcast check runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from ..bus import EventBus
from ..connectors import Connector
from ..models import EventKind, HubEvent, Platform, User, parse_iso, utcnow
from ..settings import SettingsService
from ..status import StatusRegistry
from .auth import QuotaExhausted, YouTubeAuth, error_reason
from .quota import next_reset

LIVE_CHECK_SECONDS = 300
ENDING_CHECK_SECONDS = 30
SUBSCRIBER_CHECK_SECONDS = 600
CHAT_RETRY_MAX_SECONDS = 60
QUOTA_WAIT_CHUNK_SECONDS = 300
CHAT_ENDED_REASONS = ("liveChatEnded", "liveChatNotFound", "liveChatDisabled", "forbidden")


def _ts(value: str | None) -> datetime:
    if not value:
        return utcnow()
    try:
        return parse_iso(value)
    except ValueError:
        return utcnow()


def _names(csv: str) -> set[str]:
    return {n.strip().lower().lstrip("@") for n in csv.split(",") if n.strip()}


def _keywords(csv: str) -> list[str]:
    return [k.strip().lower() for k in csv.split(",") if k.strip()]


def _amount(micros: Any) -> float:
    try:
        return round(int(micros) / 1_000_000, 2)
    except (TypeError, ValueError):
        return 0.0


class ChatMapper:
    """Turns liveChatMessages into hub events."""

    def __init__(self, bot_names: Callable[[], set[str]] = set) -> None:
        self.bot_names = bot_names

    def user(self, author: dict[str, Any], platform: Platform) -> User | None:
        channel_id = author.get("channelId")
        if not channel_id:
            return None
        name = author.get("displayName") or ""
        badges = [
            badge
            for badge, flag in (
                ("owner", "isChatOwner"), ("moderator", "isChatModerator"),
                ("member", "isChatSponsor"), ("verified", "isVerified"),
            )
            if author.get(flag)
        ]
        login = name.lstrip("@")
        return User(
            id=str(channel_id), login=login, display_name=name or channel_id, platform=platform,
            badges=badges, is_bot=login.lower() in self.bot_names(),
        )

    def map(self, item: dict[str, Any], platform: Platform) -> HubEvent | None:
        snippet = item.get("snippet") or {}
        kind_name = snippet.get("type")
        user = self.user(item.get("authorDetails") or {}, platform)

        def event(kind: EventKind, payload: dict[str, Any]) -> HubEvent:
            return HubEvent(
                id=f"youtube-{item.get('id')}", ts=_ts(snippet.get("publishedAt")), platform=platform,
                kind=kind, user=user, payload=payload,
            )

        if kind_name == "textMessageEvent":
            text = (snippet.get("textMessageDetails") or {}).get("messageText") or snippet.get("displayMessage") or ""
            return event(EventKind.CHAT, {"text": text})
        if kind_name == "superChatEvent":
            d = snippet.get("superChatDetails") or {}
            return event(EventKind.SUPERCHAT, {
                "amount": _amount(d.get("amountMicros")), "currency": d.get("currency") or "",
                "display": d.get("amountDisplayString") or "", "message": d.get("userComment") or "",
                "tier": d.get("tier"),
            })
        if kind_name == "superStickerEvent":
            d = snippet.get("superStickerDetails") or {}
            meta = d.get("superStickerMetadata") or {}
            return event(EventKind.SUPERSTICKER, {
                "amount": _amount(d.get("amountMicros")), "currency": d.get("currency") or "",
                "display": d.get("amountDisplayString") or "", "sticker": meta.get("altText") or "",
                "sticker_id": meta.get("stickerId"), "tier": d.get("tier"),
            })
        if kind_name == "newSponsorEvent":
            d = snippet.get("newSponsorDetails") or {}
            return event(EventKind.MEMBER, {"level": d.get("memberLevelName") or "", "upgrade": bool(d.get("isUpgrade"))})
        if kind_name == "memberMilestoneChatEvent":
            d = snippet.get("memberMilestoneChatDetails") or {}
            return event(EventKind.MEMBER_MILESTONE, {
                "months": d.get("memberMonth") or 0, "level": d.get("memberLevelName") or "",
                "message": d.get("userComment") or "",
            })
        if kind_name == "membershipGiftingEvent":
            d = snippet.get("membershipGiftingDetails") or {}
            return event(EventKind.GIFT_MEMBERS, {
                "count": d.get("giftMembershipsCount") or 1, "level": d.get("giftMembershipsLevelName") or "",
            })
        # Removals: the author of these is the moderator, so the event carries no user.
        if kind_name == "messageDeletedEvent":
            deleted = (snippet.get("messageDeletedDetails") or {}).get("deletedMessageId")
            if not deleted:
                return None
            return HubEvent(
                id=f"youtube-{item.get('id')}", ts=_ts(snippet.get("publishedAt")), platform=platform,
                kind=EventKind.CHAT_DELETE, payload={"message_id": f"youtube-{deleted}"},
            )
        if kind_name == "userBannedEvent":
            details = snippet.get("userBannedDetails") or {}
            banned = (details.get("bannedUserDetails") or {}).get("channelId")
            if not banned:
                return None
            return HubEvent(
                id=f"youtube-{item.get('id')}", ts=_ts(snippet.get("publishedAt")), platform=platform,
                kind=EventKind.CHAT_CLEAR,
                payload={"user_id": str(banned), "ban": details.get("banType") or "",
                         "seconds": details.get("banDurationSeconds")},
            )
        # giftMembershipReceivedEvent (one per recipient), polls and members-only
        # mode changes aren't shown in the feed.
        return None


def stream_state(platform: Platform, live: bool, ts: str | None, id_: str, **extra: Any) -> HubEvent:
    return HubEvent(id=id_, ts=_ts(ts), platform=platform, kind=EventKind.STREAM_STATE, payload={"live": live, **extra})


@dataclass
class Broadcast:
    id: str
    title: str
    chat_id: str | None
    platform: Platform
    started_at: str | None
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    chat_ended: bool = False


class YouTubeConnector(Connector):
    name = "youtube"
    watches = ("platforms", "accounts")

    def __init__(
        self, bus: EventBus, status: StatusRegistry, settings: SettingsService, auth: YouTubeAuth,
        is_live: Callable[[Platform], bool],
    ) -> None:
        super().__init__(bus, status)
        self.settings = settings
        self.auth = auth
        self.quota = auth.quota
        self.is_live = is_live
        self.mapper = ChatMapper(lambda: _names(self.settings.chat.bot_names))
        self.broadcasts: dict[str, Broadcast] = {}
        self._vertical_cache: dict[str, bool] = {}  # broadcast id -> vertical
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._recheck = asyncio.Event()
        self._detail = ""
        # Session "+N subs": baseline when the session went live, latest count.
        self.subscribers: int | None = None
        self.subscribers_hidden = False
        self.subscriber_baseline: int | None = None
        self._subs_checked = 0.0
        bus.on_notice("youtube.auth", self._on_auth_changed)
        bus.on_notice("secret.changed", self._on_secret_changed)
        bus.on_notice("live_state", self._on_live_state)

    def configured(self) -> str | None:
        if not self.settings.platforms.youtube_enabled:
            return "Turned off in Settings, Platforms"
        if self.auth.credentials() is None:
            return "Add your Google client in Settings, Accounts"
        if self.auth.tokens() is None:
            return "Connect your YouTube account in Settings, Accounts"
        return None

    async def _on_secret_changed(self, data: dict[str, Any]) -> None:
        if data.get("name") == "youtube_client_secret":
            self.request_restart()

    async def _on_auth_changed(self, _: dict[str, Any]) -> None:
        self.request_restart()

    async def _on_live_state(self, data: dict[str, Any]) -> None:
        if data.get("session_id") is None:
            self.subscriber_baseline = None

    # ----- status for the API ----------------------------------------------

    async def info(self) -> dict[str, Any]:
        gained = None
        if self.subscribers is not None and self.subscriber_baseline is not None:
            gained = self.subscribers - self.subscriber_baseline
        return {
            "broadcasts": [
                {"id": b.id, "title": b.title, "platform": b.platform.value, "started_at": b.started_at,
                 "chat": b.chat_id is not None and not b.chat_ended}
                for b in self.broadcasts.values()
            ],
            "quota": await self.quota.snapshot(),
            "subscribers": None if self.subscribers_hidden else self.subscribers,
            "subscribers_gained": None if self.subscribers_hidden else gained,
            "chat_interval_seconds": await self.chat_interval(None),
        }

    async def _notify_info(self) -> None:
        await self.bus.notify("youtube.info", await self.info())

    async def _set_detail(self, detail: str) -> None:
        if detail != self._detail:
            self._detail = detail
            await self.connected(detail)

    async def _describe(self) -> str:
        tokens = self.auth.tokens()
        name = (tokens.channel_title or tokens.channel_id) if tokens else "YouTube"
        live = list(self.broadcasts.values())
        if not live:
            detail = f"Connected as {name}. Not live; checking every {self.settings.platforms.youtube_offline_check_seconds}s"
        else:
            kinds = sorted({"vertical" if b.platform == Platform.YOUTUBE_VERTICAL else "horizontal" for b in live})
            detail = f"Connected as {name}. Live ({' and '.join(kinds)})"
        quota = await self.quota.snapshot()
        if quota["state"] == "warn":
            detail += f". Quota {quota['used']:,} of {quota['budget']:,} used; checking chat less often"
        return detail

    # ----- main loop ---------------------------------------------------------

    async def run(self) -> None:
        self.auth.require()
        self._recheck.clear()
        self._detail = ""
        first = True
        try:
            while True:
                if await self.quota.state() == "exhausted":
                    await self._stop_chats()
                    await self._set_detail(
                        "Today's YouTube quota budget is used up. Checks resume at midnight Pacific time"
                    )
                    await self._sleep_until_reset()
                    continue
                try:
                    active = await self._list_broadcasts()
                except QuotaExhausted:
                    continue
                await self._apply(active, first)
                if first:
                    first = False
                await self._set_detail(await self._describe())
                await self._maybe_check_subscribers()
                await self._notify_info()
                await self._wait(self._next_check())
        finally:
            await self._stop_chats()
            self.broadcasts.clear()

    def _next_check(self) -> float:
        offline = float(self.settings.platforms.youtube_offline_check_seconds)
        if not self.broadcasts:
            return offline
        if any(b.chat_ended for b in self.broadcasts.values()):
            return min(offline, ENDING_CHECK_SECONDS)  # chat is over; the broadcast should end soon
        return LIVE_CHECK_SECONDS

    async def _sleep_until_reset(self) -> None:
        wait = max(1.0, (next_reset() - utcnow()).total_seconds())
        with contextlib.suppress(TimeoutError):
            # Wake early if the budget is raised in settings (that restarts the connector anyway).
            await asyncio.wait_for(self._recheck.wait(), timeout=min(wait, QUOTA_WAIT_CHUNK_SECONDS))
        self._recheck.clear()

    async def _wait(self, seconds: float) -> None:
        """Sleep until the next check, a chat ending, or a chat reader failing."""
        readers = [b.task for b in self.broadcasts.values() if b.task is not None]
        recheck = asyncio.create_task(self._recheck.wait())
        try:
            await asyncio.wait([recheck, *readers], timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            recheck.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recheck
        self._recheck.clear()
        for b in self.broadcasts.values():
            if b.task is not None and b.task.done() and not b.task.cancelled():
                exc = b.task.exception()
                b.task = None
                if exc is not None:
                    raise exc

    async def _list_broadcasts(self) -> list[dict[str, Any]]:
        resp = await self.auth.api(
            "liveBroadcasts.list", "/liveBroadcasts",
            {"part": "id,snippet,contentDetails,status", "broadcastStatus": "active", "mine": "true", "maxResults": 50},
        )
        if resp.status_code >= 400:
            raise ConnectionError(f"YouTube couldn't list your broadcasts ({resp.status_code} {error_reason(resp)})")
        return list(resp.json().get("items") or [])

    async def _is_vertical(self, item: dict[str, Any]) -> bool:
        broadcast_id = item["id"]
        if broadcast_id in self._vertical_cache:
            return self._vertical_cache[broadcast_id]
        keywords = _keywords(self.settings.platforms.youtube_vertical_keywords)
        title = ((item.get("snippet") or {}).get("title") or "").lower()
        vertical = any(k in title for k in keywords)
        stream_id = (item.get("contentDetails") or {}).get("boundStreamId")
        if not vertical and keywords and stream_id:
            try:
                resp = await self.auth.api("liveStreams.list", "/liveStreams", {"part": "snippet", "id": stream_id})
                if resp.status_code == 200:
                    streams = resp.json().get("items") or []
                    name = ((streams[0].get("snippet") or {}).get("title") or "").lower() if streams else ""
                    vertical = any(k in name for k in keywords)
            except (httpx.HTTPError, QuotaExhausted) as exc:
                self.log.warning("Couldn't read the stream key for broadcast %s: %s", broadcast_id, exc)
                return False  # not cached, so it's looked up again next time
        self._vertical_cache[broadcast_id] = vertical
        return vertical

    async def _apply(self, items: list[dict[str, Any]], first: bool) -> None:
        include_vertical = self.settings.platforms.youtube_include_vertical
        seen: dict[str, Broadcast] = {}
        for item in items:
            snippet = item.get("snippet") or {}
            vertical = await self._is_vertical(item)
            if vertical and not include_vertical:
                continue
            seen[item["id"]] = Broadcast(
                id=item["id"], title=snippet.get("title") or "", chat_id=snippet.get("liveChatId"),
                platform=Platform.YOUTUBE_VERTICAL if vertical else Platform.YOUTUBE,
                started_at=snippet.get("actualStartTime"),
            )

        before = {p for p in (Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL) if any(b.platform == p for b in self.broadcasts.values())}
        # Ended broadcasts.
        for broadcast_id in [bid for bid in self.broadcasts if bid not in seen]:
            b = self.broadcasts.pop(broadcast_id)
            await self._stop_chat(b)
        # New broadcasts.
        for broadcast_id, b in seen.items():
            if broadcast_id not in self.broadcasts:
                self.broadcasts[broadcast_id] = b
                self.log.info("Found %s broadcast %s: %s", b.platform, b.id, b.title)
                self._start_chat(b)
            elif self.broadcasts[broadcast_id].task is None and not self.broadcasts[broadcast_id].chat_ended:
                self._start_chat(self.broadcasts[broadcast_id])  # a reader that failed earlier
        after = {p for p in (Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL) if any(b.platform == p for b in self.broadcasts.values())}

        stamp = int(time.time() * 1000)
        for platform in (Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL):
            if platform in after and (platform not in before or first):
                b = min((b for b in self.broadcasts.values() if b.platform == platform), key=lambda b: b.started_at or "")
                await self.bus.publish(stream_state(
                    platform, True, b.started_at, f"youtube-online-{b.id}-{stamp}", broadcast_id=b.id, title=b.title,
                ))
            elif platform in before and platform not in after:
                await self.bus.publish(stream_state(platform, False, None, f"youtube-offline-{platform.value}-{stamp}"))
            elif first and platform not in after and self.is_live(platform):
                # Live as far as we know (resumed after a restart) but not any more.
                await self.bus.publish(stream_state(
                    platform, False, None, f"youtube-offline-check-{platform.value}-{stamp}", reason="not_live_on_connect",
                ))

    # ----- chat ----------------------------------------------------------------

    def _start_chat(self, b: Broadcast) -> None:
        if b.chat_id:
            b.task = asyncio.create_task(self._read_chat(b), name=f"youtube-chat-{b.id}")

    async def _stop_chat(self, b: Broadcast) -> None:
        if b.task is not None:
            b.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await b.task
            b.task = None

    async def _stop_chats(self) -> None:
        for b in list(self.broadcasts.values()):
            await self._stop_chat(b)

    async def chat_interval(self, suggested_ms: int | None) -> float:
        interval = max((suggested_ms or 0) / 1000, float(self.settings.platforms.youtube_chat_min_seconds))
        if await self.quota.state() == "warn":
            interval *= 2
        return interval

    async def _read_chat(self, b: Broadcast) -> None:
        """Poll one broadcast's chat until it ends. Network trouble retries here;
        sign-in problems end the task with the error, which the main loop raises."""
        page_token: str | None = None
        retry = 2.0
        while True:
            params: dict[str, Any] = {"liveChatId": b.chat_id, "part": "id,snippet,authorDetails", "maxResults": 2000}
            if page_token:
                params["pageToken"] = page_token
            try:
                resp = await self.auth.api("liveChatMessages.list", "/liveChat/messages", params)
            except QuotaExhausted:
                self._recheck.set()  # the main loop pauses until the reset
                return
            except httpx.HTTPError as exc:
                self.log.warning("YouTube chat check failed (%s); retrying in %ds", exc, int(retry))
                await asyncio.sleep(retry)
                retry = min(retry * 2, CHAT_RETRY_MAX_SECONDS)
                continue
            reason = error_reason(resp)
            if resp.status_code in (403, 404) and reason in CHAT_ENDED_REASONS:
                self.log.info("Chat for broadcast %s ended (%s)", b.id, reason)
                b.chat_ended = True
                self._recheck.set()
                return
            if resp.status_code == 400 and reason == "pageTokenInvalid":
                page_token = None
                continue
            if resp.status_code >= 400:
                wait = retry if reason != "rateLimitExceeded" else max(retry, 10.0)
                self.log.warning("YouTube chat check failed (%s %s); retrying in %ds", resp.status_code, reason, int(wait))
                await asyncio.sleep(wait)
                retry = min(retry * 2, CHAT_RETRY_MAX_SECONDS)
                continue
            retry = 2.0
            body = resp.json()
            for item in body.get("items") or []:
                await self._message(item, b.platform)
            page_token = body.get("nextPageToken") or page_token
            if body.get("offlineAt"):
                b.chat_ended = True
                self._recheck.set()
                return
            await asyncio.sleep(await self.chat_interval(body.get("pollingIntervalMillis")))

    async def _message(self, item: dict[str, Any], platform: Platform) -> None:
        message_id = item.get("id") or ""
        if not message_id or message_id in self._seen:
            return
        self._seen[message_id] = None
        if len(self._seen) > 5000:
            self._seen.popitem(last=False)
        try:
            event = self.mapper.map(item, platform)
        except Exception:
            self.log.exception("Couldn't read a YouTube chat message")
            return
        if event is not None:
            await self.bus.publish(event)

    # ----- subscribers ---------------------------------------------------------

    async def _maybe_check_subscribers(self) -> None:
        if not self.settings.platforms.youtube_track_subscribers or not self.broadcasts:
            return
        if time.monotonic() - self._subs_checked < SUBSCRIBER_CHECK_SECONDS and self.subscribers is not None:
            return
        self._subs_checked = time.monotonic()
        try:
            resp = await self.auth.api("channels.list", "/channels", {"part": "statistics", "mine": "true"})
        except (httpx.HTTPError, QuotaExhausted) as exc:
            self.log.warning("Couldn't read the subscriber count: %s", exc)
            return
        if resp.status_code != 200 or not resp.json().get("items"):
            return
        stats = resp.json()["items"][0].get("statistics") or {}
        self.subscribers_hidden = bool(stats.get("hiddenSubscriberCount"))
        try:
            self.subscribers = int(stats.get("subscriberCount"))
        except (TypeError, ValueError):
            return
        if self.subscriber_baseline is None:
            self.subscriber_baseline = self.subscribers
