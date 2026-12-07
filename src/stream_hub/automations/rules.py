"""Automation rules: "when this happens, do that".

A rule has one trigger (a stream event, or a platform going live or offline),
optional filters (platform, a minimum amount, a reward name), one action, and
a cooldown. Rules are stored in the ``automations`` settings section, so they
are exported and imported with the other settings.

This module is pure: it describes rules and decides whether an event matches.
``engine.py`` runs the actions.

Safety:
- There are no rules until you make one, and none send chat by default.
- Chat is its own action ("Send chat as the bot") that you have to pick, it
  needs a cooldown of at least ``MIN_CHAT_COOLDOWN`` seconds, it is skipped for
  fake events from the dashboard, and chat messages are never a trigger, so a
  rule can't answer its own message.
- Starting or stopping the stream isn't offered as an action.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import EventKind, HubEvent, Platform

MIN_CHAT_COOLDOWN = 10
MAX_RULES = 100

Trigger = Literal[
    "follow", "subscribe", "gift_subs", "cheer", "raid", "redemption",
    "member", "gift_members", "superchat", "went_live", "went_offline",
]
Action = Literal[
    "obs_scene", "obs_source", "obs_mute", "obs_record", "obs_replay",
    "sb_action", "tp_event", "marker", "chat",
]


@dataclass(frozen=True)
class TriggerInfo:
    label: str
    kinds: frozenset[EventKind] = frozenset()
    amount_key: str | None = None  # payload field compared with min_amount
    amount_label: str | None = None


TRIGGERS: dict[str, TriggerInfo] = {
    "follow": TriggerInfo("Follow", frozenset({EventKind.FOLLOW})),
    "subscribe": TriggerInfo("New sub or resub", frozenset({EventKind.SUBSCRIBE, EventKind.RESUB})),
    "gift_subs": TriggerInfo("Gift subs", frozenset({EventKind.GIFT_SUBS}), "count", "At least this many subs"),
    "cheer": TriggerInfo("Cheer", frozenset({EventKind.CHEER}), "bits", "At least this many bits"),
    "raid": TriggerInfo("Raid", frozenset({EventKind.RAID}), "viewers", "At least this many viewers"),
    "redemption": TriggerInfo("Channel point redemption", frozenset({EventKind.REDEMPTION})),
    "member": TriggerInfo("New YouTube member", frozenset({EventKind.MEMBER})),
    "gift_members": TriggerInfo(
        "Gifted YouTube memberships", frozenset({EventKind.GIFT_MEMBERS}), "count", "At least this many memberships"
    ),
    "superchat": TriggerInfo(
        "Super Chat or Super Sticker", frozenset({EventKind.SUPERCHAT, EventKind.SUPERSTICKER}), "amount",
        "At least this amount (in its own currency)",
    ),
    "went_live": TriggerInfo("A platform went live"),
    "went_offline": TriggerInfo("A platform went offline"),
}

ACTIONS: dict[str, str] = {
    "obs_scene": "Switch OBS scene",
    "obs_source": "Show, hide or toggle an OBS source",
    "obs_mute": "Mute, unmute or toggle an OBS audio source",
    "obs_record": "Start, stop or toggle OBS recording",
    "obs_replay": "Save the OBS replay buffer",
    "sb_action": "Run a Streamer.bot action",
    "tp_event": "Fire the Touch Portal event \"Automation rule fired\"",
    "marker": "Mark a timestamp",
    "chat": "Send chat as the bot (Streamer.bot)",
}

PLATFORM_LABELS = {
    Platform.TWITCH: "Twitch", Platform.YOUTUBE: "YouTube", Platform.YOUTUBE_VERTICAL: "YouTube (vertical)",
}
TEMPLATE_FIELDS = ("user", "amount", "platform", "reward")


def _new_id() -> str:
    return uuid4().hex[:12]


class AutomationRule(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    id: str = Field(default_factory=_new_id, max_length=40)
    name: str = Field(..., max_length=80)
    enabled: bool = True
    trigger: Trigger
    platform: Literal["any", "twitch", "youtube"] = "any"
    min_amount: float = Field(0, ge=0, le=1_000_000)
    reward: str = Field("", max_length=100, description="Redemptions only: the reward's name (any case)")
    action: Action
    target: str = Field("", max_length=200, description="Scene, source, audio source or Streamer.bot action")
    scene: str = Field("", max_length=200, description="Scene of the source; empty means the current scene")
    mode: Literal["toggle", "on", "off"] = "toggle"
    message: str = Field("", max_length=500, description="Chat message or marker label")
    chat_target: Literal["live", "twitch", "youtube"] = "live"
    cooldown_seconds: int = Field(30, ge=0, le=86_400)

    @field_validator("name", "reward", "target", "scene", "message")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value:
            raise ValueError("Give the rule a name")
        return value

    @model_validator(mode="after")
    def _check_action(self) -> AutomationRule:
        if self.action in ("obs_scene", "obs_source", "sb_action") and not self.target:
            what = {"obs_scene": "scene", "obs_source": "source", "sb_action": "Streamer.bot action"}[self.action]
            raise ValueError(f"Name the {what} for this rule")
        if self.action == "chat":
            if not self.message:
                raise ValueError("Type the chat message for this rule")
            if self.cooldown_seconds < MIN_CHAT_COOLDOWN:
                raise ValueError(f"Rules that send chat need a cooldown of at least {MIN_CHAT_COOLDOWN} seconds")
        return self


@dataclass
class Context:
    """What happened, for filters, templates and action arguments."""

    trigger: str
    platform: Platform | None = None
    user: str = ""
    amount: float | None = None
    reward: str = ""
    fake: bool = False

    @property
    def platform_label(self) -> str:
        return PLATFORM_LABELS.get(self.platform, self.platform.value) if self.platform else ""

    def fields(self) -> dict[str, str]:
        amount = "" if self.amount is None else f"{self.amount:g}"
        return {"user": self.user, "amount": amount, "platform": self.platform_label, "reward": self.reward}


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def context_for(event: HubEvent, went_live: bool | None = None) -> Context | None:
    """The trigger an event stands for, or None. `went_live` is set for real live/offline changes."""
    fake = bool(event.payload.get("fake"))
    if went_live is not None:
        return Context("went_live" if went_live else "went_offline", event.platform, fake=fake)
    for trigger, info in TRIGGERS.items():
        if event.kind in info.kinds:
            p = event.payload
            amount = _number(p.get(info.amount_key)) if info.amount_key else None
            return Context(
                trigger, event.platform, user=event.user.display_name if event.user else "",
                amount=amount, reward=str(p.get("reward") or ""), fake=fake,
            )
    return None


def matches(rule: AutomationRule, ctx: Context) -> bool:
    if not rule.enabled or rule.trigger != ctx.trigger:
        return False
    if rule.platform == "twitch" and ctx.platform != Platform.TWITCH:
        return False
    if rule.platform == "youtube" and ctx.platform not in (Platform.YOUTUBE, Platform.YOUTUBE_VERTICAL):
        return False
    info = TRIGGERS[rule.trigger]
    if info.amount_key and (ctx.amount or 0) < rule.min_amount:
        return False
    if rule.trigger == "redemption" and rule.reward and rule.reward.lower() != ctx.reward.lower():
        return False
    return True


def render(template: str, ctx: Context) -> str:
    """Fill in {user}, {amount}, {platform} and {reward}. Other braces are left as they are."""
    text = template
    for key, value in ctx.fields().items():
        text = text.replace("{" + key + "}", value)
    return text


def sample_context(rule: AutomationRule) -> Context:
    """Made-up details for the Test button."""
    platform = Platform.YOUTUBE if rule.platform == "youtube" or rule.trigger in (
        "member", "gift_members", "superchat") else Platform.TWITCH
    info = TRIGGERS[rule.trigger]
    amount = max(rule.min_amount, 1.0) if info.amount_key else None
    return Context(rule.trigger, platform, user="TestViewer" if rule.trigger not in ("went_live", "went_offline") else "",
                   amount=amount, reward=rule.reward or ("Test reward" if rule.trigger == "redemption" else ""))


def describe() -> dict[str, Any]:
    """Trigger and action lists for the settings page."""
    return {
        "triggers": [
            {"id": k, "label": v.label, "amount_label": v.amount_label} for k, v in TRIGGERS.items()
        ],
        "actions": [{"id": k, "label": v} for k, v in ACTIONS.items()],
        "template_fields": list(TEMPLATE_FIELDS),
        "min_chat_cooldown": MIN_CHAT_COOLDOWN,
        "max_rules": MAX_RULES,
    }
