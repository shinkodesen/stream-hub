"""Fake events for testing the dashboard without a live stream."""

from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable
from datetime import timedelta
from uuid import uuid4

from .models import EventKind, HubEvent, Platform, User, utcnow

NAMES = [
    "viewer123", "pixelpaws", "newviewer", "generousfan", "lurker42", "longtimer",
    "fan99", "friendlystreamer", "nightowl", "cozygamer", "speedrunsam", "mossyrock",
]
CHAT_LINES = [
    "you got this", "shield build is way better tbh", "lets gooo", "first time here, hi!",
    "that dodge was clean", "what game is this?", "LUL", "gg", "how long have you been streaming?",
    "the music is a vibe", "one more try", "chat is so wholesome today",
]
VOICE_LINES = [
    "Alright chat, third attempt on this boss.",
    "Oh, welcome in, thanks for the follow.",
    "Wait, what? Ten gifted subs? That's insane, thank you so much.",
    "Raiders! Welcome in, we are mid boss fight so you're right on time.",
    "Let me check the settings real quick.",
    "Okay, I think I've got the pattern down now.",
]
REWARDS = [("Hydrate", 100), ("Pick the next song", 500), ("Say something nice", 250)]
BOT = User(id="bot", login="streambot", display_name="StreamBot", platform=Platform.TWITCH, is_bot=True)


TWITCH_BADGE_VERSIONS = {"subscriber": "12", "vip": "1", "moderator": "1"}


def _user(platform: Platform = Platform.TWITCH, name: str | None = None) -> User:
    name = name or random.choice(NAMES)
    color = random.choice(["#9b8cff", "#ff8f6b", "#5fd3a5", "#f2c14e", "#7fb8ff"])
    if platform == Platform.TWITCH:
        badges = random.sample(list(TWITCH_BADGE_VERSIONS), k=random.randint(0, 1))
        badge_ids = [f"{b}/{TWITCH_BADGE_VERSIONS[b]}" for b in badges]
    else:
        badges = random.sample(["member", "moderator"], k=random.randint(0, 1))
        badge_ids = []
    return User(id=name, login=name.lower(), display_name=name, platform=platform, badges=badges,
                badge_ids=badge_ids, color=color)


# Recent fake chat, so the fake removals have something to remove.
_recent_chat: deque[HubEvent] = deque(maxlen=50)


def _remember(event: HubEvent) -> HubEvent:
    _recent_chat.append(event)
    return event


def _last_chat() -> HubEvent | None:
    return _recent_chat[-1] if _recent_chat else None


def delete_last_chat() -> HubEvent:
    """Removes the newest fake chat message (or names a message that doesn't exist)."""
    last = _last_chat()
    platform = last.platform if last else Platform.TWITCH
    return HubEvent(platform=platform, kind=EventKind.CHAT_DELETE, user=last.user if last else None,
                    payload={"message_id": last.id if last else "none"})


def timeout_last_chatter() -> HubEvent:
    last = _last_chat()
    user = last.user if last and last.user else _user()
    return HubEvent(platform=user.platform, kind=EventKind.CHAT_CLEAR, user=user, payload={"user_id": user.id})


def clear_chat() -> HubEvent:
    return HubEvent(platform=Platform.TWITCH, kind=EventKind.CHAT_CLEAR, payload={})


def _platform() -> Platform:
    return random.choice([Platform.TWITCH, Platform.TWITCH, Platform.YOUTUBE])


def chat(platform: Platform | None = None) -> HubEvent:
    p = platform or _platform()
    return _remember(
        HubEvent(platform=p, kind=EventKind.CHAT, user=_user(p), payload={"text": random.choice(CHAT_LINES)})
    )


EMOTE_URL = "https://static-cdn.jtvnw.net/emoticons/v2/{id}/default/dark/1.0"


def emote_chat() -> HubEvent:
    """Twitch chat with global emotes and a reply, shaped like the EventSub connector's."""
    fragments = [
        {"type": "text", "text": "that dodge was clean "},
        {"type": "emote", "text": "PogChamp", "id": "305954156", "url": EMOTE_URL.format(id="305954156")},
        {"type": "text", "text": " "},
        {"type": "mention", "text": "@friendlystreamer"},
        {"type": "text", "text": " "},
        {"type": "emote", "text": "Kappa", "id": "25", "url": EMOTE_URL.format(id="25")},
    ]
    return _remember(HubEvent(
        platform=Platform.TWITCH, kind=EventKind.CHAT, user=_user(Platform.TWITCH),
        payload={
            "text": "".join(f["text"] for f in fragments),
            "fragments": fragments,
            "reply_to": {"user": "friendlystreamer", "text": "did you see that??"},
        },
    ))


def bot_chat() -> HubEvent:
    return _remember(HubEvent(
        platform=Platform.TWITCH, kind=EventKind.CHAT, user=BOT,
        payload={"text": "Welcome! Type !discord to join the community."},
    ))


def transcript(hidden: bool = False) -> HubEvent:
    start = utcnow() - timedelta(seconds=3)
    text = random.choice(["mm", "uh", "[music]", "Thank you."]) if hidden else random.choice(VOICE_LINES)
    return HubEvent(
        ts=start, platform=Platform.HUB, kind=EventKind.TRANSCRIPT,
        payload={
            "text": text,
            "end_ts": (start + timedelta(seconds=2.5)).isoformat(),
            "avg_logprob": -1.4 if hidden else -0.2,
            "no_speech_prob": 0.7 if hidden else 0.01,
            "hidden": hidden,
        },
    )


def _simple(kind: EventKind, payload: Callable[[], dict[str, object]], platform: Platform = Platform.TWITCH) -> Callable[[], HubEvent]:
    return lambda: HubEvent(platform=platform, kind=kind, user=_user(platform), payload=payload())


def gift_subs() -> HubEvent:
    count = random.choice([1, 5, 10, 20])
    recipients = random.sample(NAMES, k=min(count, len(NAMES)))
    return HubEvent(
        platform=Platform.TWITCH, kind=EventKind.GIFT_SUBS, user=_user(name="generousfan"),
        payload={"count": count, "tier": "1000", "recipients": recipients},
    )


def stream_state(platform: Platform, live: bool) -> Callable[[], HubEvent]:
    return lambda: HubEvent(
        id=f"state-{uuid4().hex}", platform=platform, kind=EventKind.STREAM_STATE, payload={"live": live}
    )


def superchat() -> HubEvent:
    amount = random.choice([2, 5, 10, 20, 50])
    return HubEvent(
        platform=Platform.YOUTUBE, kind=EventKind.SUPERCHAT, user=_user(Platform.YOUTUBE),
        payload={"amount": amount, "currency": "USD", "display": f"${amount:.2f}",
                 "message": "great stream, first time catching you live"},
    )


def watch_streak() -> HubEvent:
    streak = random.choice([3, 5, 7, 10])
    return HubEvent(
        platform=Platform.TWITCH, kind=EventKind.CHAT_NOTICE, user=_user(),
        payload={"notice": "watch_streak", "summary": f"is on a {streak}-stream watch streak (+450 points)",
                 "message": "never missing one", "details": {"streak_count": streak, "channel_points_awarded": 450}},
    )


FAKE_KINDS: dict[str, tuple[str, Callable[[], HubEvent]]] = {
    "chat": ("Chat message", chat),
    "emote_chat": ("Chat with emotes", emote_chat),
    "bot_chat": ("Bot message", bot_chat),
    "chat_delete": ("Delete last chat message", delete_last_chat),
    "chat_timeout": ("Time out last chatter", timeout_last_chatter),
    "chat_clear": ("Clear Twitch chat", clear_chat),
    "transcript": ("Voice segment", transcript),
    "transcript_hidden": ("Voice (low confidence)", lambda: transcript(hidden=True)),
    "follow": ("Follow", _simple(EventKind.FOLLOW, dict)),
    "subscribe": ("Subscribe", _simple(EventKind.SUBSCRIBE, lambda: {"tier": "1000", "gifted": False})),
    "resub": ("Resub", _simple(EventKind.RESUB, lambda: {"tier": "1000", "months": random.randint(2, 40),
                                                       "message": "still here!"})),
    "gift_subs": ("Gift subs", gift_subs),
    "cheer": ("Cheer", _simple(EventKind.CHEER, lambda: {"bits": random.choice([100, 500, 1000]),
                                                       "message": "Cheer100 nice"})),
    "raid": ("Raid", _simple(EventKind.RAID, lambda: {"viewers": random.randint(5, 200)})),
    "watch_streak": ("Watch streak", watch_streak),
    "redemption": ("Redemption", _simple(EventKind.REDEMPTION, lambda: dict(
        zip(("reward", "cost"), random.choice(REWARDS), strict=True)))),
    "member": ("YouTube member", _simple(EventKind.MEMBER, lambda: {"level": "Member"}, Platform.YOUTUBE)),
    "superchat": ("Super Chat", superchat),
    "supersticker": ("Super Sticker", _simple(EventKind.SUPERSTICKER, lambda: {
        "amount": 2, "currency": "USD", "display": "$2.00", "sticker": "Dancing cat"}, Platform.YOUTUBE)),
    "member_milestone": ("Member milestone", _simple(EventKind.MEMBER_MILESTONE, lambda: {
        "months": random.choice([3, 6, 12, 24]), "level": "Member", "message": "love this community"}, Platform.YOUTUBE)),
    "gift_members": ("Gifted memberships", _simple(EventKind.GIFT_MEMBERS, lambda: {
        "count": random.choice([1, 5, 10]), "level": "Member"}, Platform.YOUTUBE)),
    "twitch_live": ("Twitch goes live", stream_state(Platform.TWITCH, True)),
    "twitch_offline": ("Twitch goes offline", stream_state(Platform.TWITCH, False)),
    "youtube_live": ("YouTube goes live", stream_state(Platform.YOUTUBE, True)),
    "youtube_offline": ("YouTube goes offline", stream_state(Platform.YOUTUBE, False)),
    "youtube_vertical_live": ("YouTube vertical goes live", stream_state(Platform.YOUTUBE_VERTICAL, True)),
    "youtube_vertical_offline": ("YouTube vertical goes offline", stream_state(Platform.YOUTUBE_VERTICAL, False)),
}


def make_fake(kind: str) -> HubEvent:
    return FAKE_KINDS[kind][1]()
