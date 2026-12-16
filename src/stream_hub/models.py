"""Normalized event model shared by every connector.

Payload conventions by kind (all optional unless noted):

- chat:             {text*, fragments, reply_to, bits, highlighted}
- chat_delete:      {message_id*}         (the hub id of the removed chat message; live only, not stored)
- chat_clear:       {user_id}             (that user's messages on this platform were removed by a
                                           timeout or ban; without user_id the whole chat was cleared;
                                           live only, not stored)
- follow:           {}
- subscribe:        {tier, gifted, message}
- resub:            {tier, months, streak, message}
- gift_subs:        {count*, tier, recipients}
- cheer:            {bits*, message}
- raid:             {viewers*}             (user = the raider)
- redemption:       {reward*, cost, input}
- member:           {level}
- member_milestone: {months*, message}
- gift_members:     {count*}
- superchat:        {amount*, currency*, display*, message}
- supersticker:     {amount, currency, display, sticker}
- transcript:       {text*, end_ts, words, avg_logprob, no_speech_prob, hidden}
- stream_state:     {live*}
- marker:           {label, source}       (a timestamp you marked, e.g. from Touch Portal)
- system:           {connector, state, detail}
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, field_serializer


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """UTC ISO-8601 with millisecond precision and a Z suffix (sorts lexically)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class Platform(StrEnum):
    TWITCH = "twitch"
    YOUTUBE = "youtube"
    YOUTUBE_VERTICAL = "youtube-vertical"
    OBS = "obs"
    HUB = "hub"


class EventKind(StrEnum):
    CHAT = "chat"
    FOLLOW = "follow"
    SUBSCRIBE = "subscribe"
    RESUB = "resub"
    GIFT_SUBS = "gift_subs"
    CHEER = "cheer"
    RAID = "raid"
    REDEMPTION = "redemption"
    MEMBER = "member"
    MEMBER_MILESTONE = "member_milestone"
    GIFT_MEMBERS = "gift_members"
    SUPERCHAT = "superchat"
    SUPERSTICKER = "supersticker"
    TRANSCRIPT = "transcript"
    OBS = "obs"
    STREAM_STATE = "stream_state"
    SYSTEM = "system"
    MARKER = "marker"
    CHAT_NOTICE = "chat_notice"  # Twitch chat notices such as watch streaks and announcements
    CHAT_DELETE = "chat_delete"  # a moderator removed one chat message
    CHAT_CLEAR = "chat_clear"  # a user's messages (timeout or ban), or the whole chat, were removed


# Stream events that are stored in the `events` table.
STORED_EVENT_KINDS: frozenset[EventKind] = frozenset(
    {
        EventKind.FOLLOW,
        EventKind.SUBSCRIBE,
        EventKind.RESUB,
        EventKind.GIFT_SUBS,
        EventKind.CHEER,
        EventKind.RAID,
        EventKind.REDEMPTION,
        EventKind.MEMBER,
        EventKind.MEMBER_MILESTONE,
        EventKind.GIFT_MEMBERS,
        EventKind.SUPERCHAT,
        EventKind.SUPERSTICKER,
        EventKind.STREAM_STATE,
        EventKind.MARKER,
        EventKind.CHAT_NOTICE,
    }
)


class User(BaseModel):
    id: str
    login: str
    display_name: str
    platform: Platform
    badges: list[str] = Field(default_factory=list)
    # Twitch only: "set_id/version" for each badge (e.g. "subscriber/12"), for badge images.
    badge_ids: list[str] = Field(default_factory=list)
    color: str | None = None
    is_bot: bool = False


class HubEvent(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    session_id: int | None = None
    ts: datetime = Field(default_factory=utcnow)
    platform: Platform
    kind: EventKind
    user: User | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_serializer("ts")
    def _serialize_ts(self, ts: datetime) -> str:
        return iso(ts)


class ConnectorState(StrEnum):
    UNAVAILABLE = "unavailable"  # not built yet
    DISABLED = "disabled"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"
    DISCONNECTED = "disconnected"


class ConnectorStatus(BaseModel):
    name: str
    label: str
    state: ConnectorState
    detail: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)

    @field_serializer("updated_at")
    def _serialize_updated(self, ts: datetime) -> str:
        return iso(ts)
