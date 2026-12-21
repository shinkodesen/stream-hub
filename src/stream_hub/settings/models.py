"""Settings sections. Each section is a pydantic model stored as one JSON row.

Field metadata (json_schema_extra):
- apply:  "live" (default) | "reconnect" | "restart"
- labels: display labels for enum options
- hidden: not shown on the settings page
"""

from __future__ import annotations

import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import annotated_types
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..automations.rules import MAX_RULES, AutomationRule
from ..deck import MAX_BUTTONS, DeckButton
from ..logging_setup import LOG_LEVELS


def _meta(apply: str = "live", **extra: Any) -> dict[str, Any]:
    return {"apply": apply, **extra}


class SectionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ServerSettings(SectionModel):
    host: str = Field(
        "127.0.0.1",
        title="Bind address",
        description="Address the server listens on. Keep 127.0.0.1 unless you know you need another.",
        json_schema_extra=_meta("restart"),
    )
    port: int = Field(
        3000,
        ge=1024,
        le=65535,
        title="Port",
        description="Twitch and Google redirect URIs use this port, so update them if you change it.",
        json_schema_extra=_meta("restart"),
    )
    lan_dashboard: bool = Field(
        False,
        title="LAN dashboard access",
        description="Let other devices on your network (like your tablet) open the dashboard with an access token.",
        json_schema_extra=_meta("restart"),
    )
    session_resume_minutes: int = Field(
        15,
        ge=1,
        le=240,
        title="Session resume window (minutes)",
        description=(
            "If Stream Hub restarts mid-stream and comes back within this many minutes, "
            "it continues the same session once each platform confirms it's still live."
        ),
        json_schema_extra=_meta(),
    )
    open_dashboard_on_start: bool = Field(
        True,
        title="Open dashboard on start",
        description="Open the dashboard in your browser when Stream Hub starts.",
        json_schema_extra=_meta(),
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        "INFO",
        title="Log level",
        json_schema_extra=_meta(labels={lvl: lvl.title() for lvl in LOG_LEVELS}),
    )


class DataSettings(SectionModel):
    retention_days: int | None = Field(
        None,
        ge=1,
        le=3650,
        title="Retention (days)",
        description="Delete chat, events and transcripts older than this. Leave empty to keep everything.",
        json_schema_extra=_meta(),
    )
    auto_backup: Literal["off", "daily", "weekly"] = Field(
        "weekly",
        title="Automatic backups",
        json_schema_extra=_meta(labels={"off": "Off", "daily": "Daily", "weekly": "Weekly"}),
    )
    backup_keep: int = Field(
        8,
        ge=1,
        le=100,
        title="Backups to keep",
        description="Older backups are deleted automatically.",
        json_schema_extra=_meta(),
    )
    export_format: Literal["json", "markdown", "csv"] = Field(
        "json",
        title="Default export format",
        json_schema_extra=_meta(labels={"json": "JSON", "markdown": "Markdown", "csv": "CSV"}),
    )
    time_display: Literal["wall_clock", "twitch_vod", "youtube_vod"] = Field(
        "wall_clock",
        title="Default time display",
        description="How timestamps are shown on the timeline and in exports.",
        json_schema_extra=_meta(
            labels={"wall_clock": "Wall clock", "twitch_vod": "Twitch VOD offset", "youtube_vod": "YouTube VOD offset"}
        ),
    )


class AccountsSettings(SectionModel):
    twitch_client_id: str = Field(
        "",
        title="Twitch client ID",
        description="From your app at dev.twitch.tv/console/apps. The client secret is stored separately below.",
        json_schema_extra=_meta("reconnect"),
    )
    youtube_client_id: str = Field(
        "",
        title="Google client ID",
        description="From your Desktop OAuth client in Google Cloud. The client secret is stored separately below.",
        json_schema_extra=_meta("reconnect"),
    )


class PlatformsSettings(SectionModel):
    twitch_enabled: bool = Field(
        True,
        title="Twitch",
        description="Read chat and events from your Twitch channel.",
        json_schema_extra=_meta("reconnect"),
    )
    youtube_enabled: bool = Field(
        True,
        title="YouTube",
        description="Watch for your YouTube broadcasts and read their live chat, memberships and Super Chats.",
        json_schema_extra=_meta("reconnect"),
    )
    youtube_offline_check_seconds: int = Field(
        60,
        ge=30,
        le=900,
        title="YouTube: check for a broadcast every (seconds)",
        description=(
            "While you're not live on YouTube, how often Stream Hub looks for a new broadcast. "
            "Each check uses 1 quota unit, so every 60 seconds is 60 units an hour while Stream Hub is open."
        ),
        json_schema_extra=_meta("reconnect"),
    )
    youtube_chat_min_seconds: int = Field(
        10,
        ge=2,
        le=120,
        title="YouTube: check chat at most every (seconds)",
        description=(
            "Each chat check uses 5 quota units. YouTube suggests its own pace, and Stream Hub never checks "
            "faster than this. Every 10 seconds is about 1,800 units an hour for each live chat."
        ),
        json_schema_extra=_meta("reconnect"),
    )
    youtube_include_vertical: bool = Field(
        True,
        title="YouTube: include vertical broadcasts",
        description="Also read chat from a second, vertical broadcast (for example Aitum Vertical). Doubles chat quota use.",
        json_schema_extra=_meta("reconnect"),
    )
    youtube_vertical_keywords: str = Field(
        "vertical, shorts",
        title="YouTube: vertical broadcast keywords",
        description=(
            "Comma-separated. A broadcast is treated as vertical when its title or its stream key's name in "
            "YouTube Studio contains one of these words. Naming the vertical stream key \"Vertical\" is the easiest way."
        ),
        json_schema_extra=_meta("reconnect"),
    )
    youtube_track_subscribers: bool = Field(
        True,
        title="YouTube: count new subscribers",
        description="Check your subscriber count every 10 minutes while live to show +N subs for the session (1 unit each). YouTube rounds large counts.",
        json_schema_extra=_meta("reconnect"),
    )
    youtube_quota_budget: int = Field(
        10_000,
        ge=100,
        le=1_000_000,
        title="YouTube: daily quota budget (units)",
        description="Google gives a new project 10,000 units a day, reset at midnight Pacific time. Stream Hub stops calling YouTube once this many are used.",
        json_schema_extra=_meta(),
    )
    youtube_quota_warn_percent: int = Field(
        80,
        ge=10,
        le=100,
        title="YouTube: quota warning at (%)",
        description="Past this share of the budget, Stream Hub warns you and checks chat half as often.",
        json_schema_extra=_meta(),
    )


class StreamerbotSettings(SectionModel):
    enabled: bool = Field(
        True,
        title="Connect to Streamer.bot",
        json_schema_extra=_meta("reconnect"),
    )
    host: str = Field("127.0.0.1", title="Host", json_schema_extra=_meta("reconnect"))
    port: int = Field(
        8080,
        ge=1,
        le=65535,
        title="Port",
        description="Streamer.bot: Servers/Clients, WebSocket Server. The default is 8080.",
        json_schema_extra=_meta("reconnect"),
    )
    endpoint: str = Field(
        "/",
        title="Endpoint",
        description="Only change this if you changed it in Streamer.bot.",
        json_schema_extra=_meta("reconnect"),
    )
    send_action: str = Field(
        "Hub: Send Chat",
        title="Send-chat action",
        description="The Streamer.bot action that posts your replies as the bot account.",
        json_schema_extra=_meta(),
    )
    default_reply_target: Literal["live", "twitch", "youtube"] = Field(
        "live",
        title="Default reply target",
        json_schema_extra=_meta(labels={"live": "All live platforms", "twitch": "Twitch", "youtube": "YouTube"}),
    )

    @field_validator("endpoint")
    @classmethod
    def _leading_slash(cls, value: str) -> str:
        value = value.strip() or "/"
        return value if value.startswith("/") else f"/{value}"


class ObsSettings(SectionModel):
    enabled: bool = Field(
        True,
        title="Connect to OBS",
        json_schema_extra=_meta("reconnect"),
    )
    host: str = Field("127.0.0.1", title="Host", json_schema_extra=_meta("reconnect"))
    port: int = Field(
        4455,
        ge=1,
        le=65535,
        title="Port",
        description="OBS: Tools, WebSocket Server Settings. The default is 4455.",
        json_schema_extra=_meta("reconnect"),
    )
    reconnect_seconds: int = Field(
        5,
        ge=2,
        le=60,
        title="Check for OBS every (seconds)",
        description="While OBS isn't running, Stream Hub quietly tries again this often.",
        json_schema_extra=_meta(),
    )
    mic_input: str = Field(
        "",
        title="Microphone source",
        description=(
            "The OBS audio source for your mic, used by the dashboard mute button and meter. "
            "Leave empty to use OBS's first Mic/Aux device."
        ),
        json_schema_extra=_meta(),
    )
    confirm_stream_controls: bool = Field(
        True,
        title="Confirm stream and recording buttons",
        description="Ask before the dashboard starts or stops your stream or recording.",
        json_schema_extra=_meta(),
    )
    stats_interval_seconds: int = Field(
        2,
        ge=1,
        le=30,
        title="Stats check interval (seconds)",
        json_schema_extra=_meta(),
    )
    warn_dropped_percent: float = Field(
        1.0,
        ge=0,
        le=100,
        title="Warn on dropped frames above (%)",
        description="Frames lost on the way to the streaming service, usually a network problem. 0 turns this warning off.",
        json_schema_extra=_meta(),
    )
    warn_render_lag_percent: float = Field(
        1.0,
        ge=0,
        le=100,
        title="Warn on render lag above (%)",
        description="Frames OBS couldn't draw in time, usually a GPU problem. 0 turns this warning off.",
        json_schema_extra=_meta(),
    )
    warn_encoding_lag_percent: float = Field(
        1.0,
        ge=0,
        le=100,
        title="Warn on encoding lag above (%)",
        description="Frames skipped because the encoder fell behind. 0 turns this warning off.",
        json_schema_extra=_meta(),
    )
    warn_cpu_percent: int = Field(
        85,
        ge=0,
        le=100,
        title="Warn on OBS CPU use above (%)",
        description="0 turns this warning off.",
        json_schema_extra=_meta(),
    )
    warn_window_seconds: int = Field(
        30,
        ge=4,
        le=300,
        title="Warning window (seconds)",
        description="Frame warnings look at this many recent seconds, so one hiccup doesn't linger.",
        json_schema_extra=_meta(),
    )


class TouchPortalSettings(SectionModel):
    enabled: bool = Field(
        False,
        title="Connect to Touch Portal",
        description="Stream Hub connects to Touch Portal on this PC as a plugin, so your deck can use its actions, states and events.",
        json_schema_extra=_meta("reconnect"),
    )
    host: str = Field(
        "127.0.0.1",
        title="Host",
        description="Touch Portal's plugin port on this PC. Only change it if Touch Portal runs elsewhere.",
        json_schema_extra=_meta("reconnect"),
    )
    port: int = Field(12136, ge=1, le=65535, title="Port", json_schema_extra=_meta("reconnect"))
    reconnect_seconds: int = Field(
        5,
        ge=2,
        le=60,
        title="Check for Touch Portal every (seconds)",
        description="While Touch Portal isn't running, Stream Hub quietly tries again this often.",
        json_schema_extra=_meta(),
    )
    publish_last_events: bool = Field(
        True, title="Publish last follower, subscriber and raider", json_schema_extra=_meta()
    )
    publish_session_counts: bool = Field(
        True, title="Publish session follow, sub and member counts", json_schema_extra=_meta()
    )
    publish_live: bool = Field(True, title="Publish Twitch and YouTube live state", json_schema_extra=_meta())
    publish_obs: bool = Field(True, title="Publish OBS scene and mic mute", json_schema_extra=_meta())
    publish_health: bool = Field(True, title="Publish connector health", json_schema_extra=_meta())
    raid_min_viewers: int = Field(
        0,
        ge=0,
        le=1_000_000,
        title="Raid event from (viewers)",
        description="The Raid received event fires for raids with at least this many viewers. 0 fires for every raid.",
        json_schema_extra=_meta(),
    )
    gift_bomb_min: int = Field(
        5,
        ge=1,
        le=1000,
        title="Gift bomb event from (subs)",
        description="The Gift bomb event fires when someone gifts at least this many subs or memberships at once.",
        json_schema_extra=_meta(),
    )
    superchat_min_amount: float = Field(
        5.0,
        ge=0,
        le=1_000_000,
        title="Super Chat event from (amount)",
        description="In the Super Chat's own currency. 0 fires for every Super Chat.",
        json_schema_extra=_meta(),
    )


class ChatSettings(SectionModel):
    bot_messages: Literal["show", "dim", "hide"] = Field(
        "dim",
        title="Bot messages",
        json_schema_extra=_meta(labels={"show": "Show", "dim": "Show dimmed", "hide": "Hide"}),
    )
    bot_names: str = Field(
        "",
        title="Bot account names",
        description="Comma-separated. Messages from these accounts are treated as bot messages, such as your Streamer.bot bot account.",
        json_schema_extra=_meta(),
    )
    ignored_users: str = Field(
        "",
        title="Ignored users",
        description="Comma-separated. Their messages are saved but hidden from the feed.",
        json_schema_extra=_meta(),
    )
    bttv_emotes: bool = Field(
        True, title="Show BetterTTV emotes",
        description="Show your channel's and BetterTTV's global emotes in Twitch chat. Loaded from BetterTTV when Twitch connects.",
        json_schema_extra=_meta(),
    )
    show_follows: bool = Field(True, title="Show follows", json_schema_extra=_meta())
    show_chat_notices: bool = Field(
        True, title="Show chat notices",
        description="Twitch watch streaks, announcements, bits badges, charity donations and similar notices.",
        json_schema_extra=_meta(),
    )
    show_subs: bool = Field(True, title="Show subs and resubs", json_schema_extra=_meta())
    show_gift_subs: bool = Field(True, title="Show gift subs", json_schema_extra=_meta())
    show_cheers: bool = Field(True, title="Show cheers", json_schema_extra=_meta())
    show_raids: bool = Field(True, title="Show raids", json_schema_extra=_meta())
    show_redemptions: bool = Field(True, title="Show channel point redemptions", json_schema_extra=_meta())
    show_memberships: bool = Field(
        True, title="Show YouTube memberships", description="New members, milestones and gifted memberships.",
        json_schema_extra=_meta(),
    )
    show_superchats: bool = Field(True, title="Show Super Chats and Super Stickers", json_schema_extra=_meta())
    min_superchat_amount: float = Field(
        0, ge=0, le=1_000_000, title="Hide Super Chats under (amount)",
        description="In the Super Chat's own currency; amounts aren't converted. 0 shows every Super Chat.",
        json_schema_extra=_meta(),
    )
    min_cheer_bits: int = Field(
        0, ge=0, le=1_000_000, title="Hide cheers under (bits)",
        description="0 shows every cheer.", json_schema_extra=_meta(),
    )
    min_raid_viewers: int = Field(
        0, ge=0, le=1_000_000, title="Hide raids under (viewers)",
        description="0 shows every raid.", json_schema_extra=_meta(),
    )
    pin_raids: bool = Field(
        True, title="Pin raids", description="Keep raids at the top of the feed for 30 seconds.",
        json_schema_extra=_meta(),
    )
    pin_gift_subs_at: int = Field(
        5, ge=0, le=1000, title="Pin gift subs from",
        description="Pin gift bombs of at least this many subs for 30 seconds. 0 never pins.",
        json_schema_extra=_meta(),
    )
    pin_superchats_at: float = Field(
        0, ge=0, le=1_000_000, title="Pin Super Chats from (amount)",
        description="Pin Super Chats and Super Stickers of at least this amount for 30 seconds. 0 never pins.",
        json_schema_extra=_meta(),
    )
    pin_gift_members_at: int = Field(
        5, ge=0, le=1000, title="Pin gifted memberships from",
        description="Pin YouTube membership gifts of at least this many for 30 seconds. 0 never pins.",
        json_schema_extra=_meta(),
    )
    feed_history: int = Field(
        500, ge=50, le=5000, title="Feed history",
        description="How many recent items the dashboard keeps.", json_schema_extra=_meta(),
    )


class NotificationSettings(SectionModel):
    sound: bool = Field(
        True,
        title="Play a sound",
        description="A short chime in the dashboard tab. Only you hear it; nothing goes on stream.",
        json_schema_extra=_meta(),
    )
    sound_volume: int = Field(60, ge=0, le=100, title="Sound volume (%)", json_schema_extra=_meta())
    desktop: bool = Field(
        True,
        title="Show Windows notifications",
        description=(
            "Through your browser, when the dashboard isn't the window in front. The browser asks for permission "
            "the first time. Works on this PC; over the LAN browsers only allow sounds."
        ),
        json_schema_extra=_meta(),
    )
    notify_follows: bool = Field(False, title="Follows", json_schema_extra=_meta())
    notify_subs: bool = Field(True, title="Subs and resubs", json_schema_extra=_meta())
    notify_gift_subs: bool = Field(True, title="Gift subs", json_schema_extra=_meta())
    notify_cheers: bool = Field(True, title="Cheers", json_schema_extra=_meta())
    notify_raids: bool = Field(True, title="Raids", json_schema_extra=_meta())
    notify_redemptions: bool = Field(False, title="Channel point redemptions", json_schema_extra=_meta())
    notify_memberships: bool = Field(
        True, title="YouTube memberships", description="New members, milestones and gifted memberships.",
        json_schema_extra=_meta(),
    )
    notify_superchats: bool = Field(True, title="Super Chats and Super Stickers", json_schema_extra=_meta())
    notify_live: bool = Field(False, title="Going live or offline", json_schema_extra=_meta())
    min_cheer_bits: int = Field(
        0, ge=0, le=1_000_000, title="Cheers from (bits)", description="0 notifies for every cheer.",
        json_schema_extra=_meta(),
    )
    min_gift_count: int = Field(
        1, ge=1, le=1000, title="Gifts from (subs or memberships)", json_schema_extra=_meta(),
    )
    min_raid_viewers: int = Field(
        0, ge=0, le=1_000_000, title="Raids from (viewers)", description="0 notifies for every raid.",
        json_schema_extra=_meta(),
    )
    min_superchat_amount: float = Field(
        0, ge=0, le=1_000_000, title="Super Chats from (amount)",
        description="In the Super Chat's own currency. 0 notifies for every Super Chat.", json_schema_extra=_meta(),
    )


TRANSCRIPTION_MODELS = ("large-v3-turbo", "large-v3", "distil-large-v3")


class TranscriptionSettings(SectionModel):
    enabled: bool = Field(
        False,
        title="Enable transcription",
        description="Transcribe your microphone while Stream Hub runs. Turning it off stops the transcriber and frees GPU memory.",
        json_schema_extra=_meta("reconnect"),
    )
    only_while_live: bool = Field(
        True,
        title="Only while live",
        description="Run the transcriber only while you're live on Twitch or YouTube. It starts when you go live and stops, freeing GPU memory, when you go offline.",
        json_schema_extra=_meta("reconnect"),
    )
    # Picked from a device list on the settings page, so not a plain text box.
    input_device: str = Field(
        "",
        title="Microphone",
        description="The input to transcribe. Empty uses the Windows default input.",
        json_schema_extra=_meta("reconnect", hidden=True),
    )
    model: Literal["large-v3-turbo", "large-v3", "distil-large-v3"] = Field(
        "large-v3-turbo",
        title="Model",
        description="Downloaded the first time it's used. Bigger models are more accurate but use more GPU memory.",
        json_schema_extra=_meta(
            "reconnect",
            labels={
                "large-v3-turbo": "Large v3 Turbo (recommended, about 2 GB of GPU memory)",
                "large-v3": "Large v3 (most accurate, about 4 GB of GPU memory)",
                "distil-large-v3": "Distil Large v3 (English only, about 2 GB of GPU memory)",
            },
        ),
    )
    device: Literal["auto", "cuda", "cpu"] = Field(
        "auto",
        title="Run on",
        description="If the GPU can't be used, the transcriber falls back to the CPU with the smaller small.en model.",
        json_schema_extra=_meta(
            "reconnect",
            labels={
                "auto": "Automatic (NVIDIA GPU if available)",
                "cuda": "NVIDIA GPU (CUDA)",
                "cpu": "CPU (small model, less accurate)",
            },
        ),
    )
    light_gpu: bool = Field(
        False,
        title="Lighter on the GPU (for games)",
        description=(
            "Uses less GPU memory and less GPU work per phrase, so games keep their frame rate: "
            "an 8-bit model, beam size 1 and phrases of at most 15 seconds. Slightly less accurate."
        ),
        json_schema_extra=_meta("reconnect"),
    )
    language: str = Field(
        "en",
        title="Language",
        description="Two-letter code, like en or de. Leave empty to detect it for each phrase.",
        json_schema_extra=_meta("reconnect"),
    )
    hide_no_speech_above: float = Field(
        0.6,
        ge=0.0,
        le=1.0,
        title="Hide if no-speech chance is above",
        description="From 0 to 1. Segments that are probably not speech are hidden from the feed and text files. Applies to new segments.",
        json_schema_extra=_meta(),
    )
    hide_logprob_below: float = Field(
        -1.0,
        ge=-5.0,
        le=0.0,
        title="Hide if confidence is below",
        description="Average log probability, from -5 to 0. Closer to 0 hides more. Applies to new segments.",
        json_schema_extra=_meta(),
    )
    beam_size: int = Field(
        5, ge=1, le=10, title="Beam size (advanced)",
        description="Higher can be slightly more accurate but slower.", json_schema_extra=_meta("reconnect"),
    )
    vad_threshold: float = Field(
        0.5, ge=0.1, le=0.9, title="Speech detection threshold (advanced)",
        description="From 0.1 to 0.9. Higher ignores more background noise but can miss quiet speech.",
        json_schema_extra=_meta("reconnect"),
    )
    min_silence_ms: int = Field(
        500, ge=100, le=3000, title="Pause that ends a phrase (ms, advanced)",
        json_schema_extra=_meta("reconnect"),
    )
    max_segment_seconds: int = Field(
        30, ge=5, le=30, title="Longest phrase (seconds, advanced)",
        description="Longer speech without a pause is split at this length.",
        json_schema_extra=_meta("reconnect"),
    )
    condition_on_previous_text: bool = Field(
        True, title="Use the previous phrase as context (advanced)",
        description="Usually improves accuracy. Turn off if the transcript starts repeating itself.",
        json_schema_extra=_meta("reconnect"),
    )
    save_text_files: bool = Field(
        True,
        title="Save transcripts as text files",
        description="Write your voice transcript to a text file per session, as it's transcribed.",
        json_schema_extra=_meta(),
    )
    text_folder: str = Field(
        "",
        title="Transcript folder",
        description="Full path of the folder for transcript files. Leave empty to use the transcripts folder inside the data folder.",
        json_schema_extra=_meta(),
    )
    include_timestamps: bool = Field(
        True,
        title="Include timestamps",
        description="Start each line with the local time you said it, like [19:02:08].",
        json_schema_extra=_meta(),
    )
    save_outside_sessions: bool = Field(
        True,
        title="Save voice outside a stream",
        description="When you're not live, save your transcript to a file per day instead of skipping it.",
        json_schema_extra=_meta(),
    )

    @field_validator("language")
    @classmethod
    def _language_code(cls, value: str) -> str:
        value = value.strip().lower()
        if value and not (2 <= len(value) <= 3 and value.isalpha()):
            raise ValueError("Enter a two-letter language code like en, or leave it empty")
        return value

    @field_validator("text_folder")
    @classmethod
    def _absolute_folder(cls, value: str) -> str:
        value = value.strip()
        if value and not Path(value).is_absolute():
            raise ValueError(r"Enter a full path, like C:\Users\you\Documents\Transcripts, or leave it empty")
        return value


class AutomationsSettings(SectionModel):
    enabled: bool = Field(
        True,
        title="Run automation rules",
        description="Turn off to pause every rule below without deleting them.",
        json_schema_extra=_meta(),
    )
    # Edited with the rule list on the settings page, not the generic form.
    rules: list[AutomationRule] = Field(
        default_factory=list, max_length=MAX_RULES, title="Rules", json_schema_extra=_meta(hidden=True)
    )

    @field_validator("rules")
    @classmethod
    def _unique_ids(cls, rules: list[AutomationRule]) -> list[AutomationRule]:
        if len({r.id for r in rules}) != len(rules):
            raise ValueError("Two rules have the same id")
        return rules


class DeckSettings(SectionModel):
    # Edited with the button list on the settings page, not the generic form.
    buttons: list[DeckButton] = Field(
        default_factory=list, max_length=MAX_BUTTONS, title="Buttons", json_schema_extra=_meta(hidden=True)
    )

    @field_validator("buttons")
    @classmethod
    def _unique_ids(cls, buttons: list[DeckButton]) -> list[DeckButton]:
        if len({b.id for b in buttons}) != len(buttons):
            raise ValueError("Two buttons have the same id")
        return buttons


class WizardState(SectionModel):
    completed: bool = False
    skipped_steps: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class SectionSpec:
    id: str
    title: str
    phase: int
    model: type[SectionModel] | None = None
    description: str = ""
    hidden: bool = False
    # Fields stored in the bootstrap TOML instead of SQLite.
    bootstrap_fields: frozenset[str] = frozenset()

    @property
    def available(self) -> bool:
        return self.model is not None


SECTIONS: list[SectionSpec] = [
    SectionSpec(
        "accounts", "Accounts and OAuth", 2, AccountsSettings,
        description="Connect Twitch and YouTube.",
    ),
    SectionSpec("platforms", "Platforms", 2, PlatformsSettings, description="Which platforms to read from."),
    SectionSpec(
        "streamerbot", "Streamer.bot", 2, StreamerbotSettings,
        description="Outgoing chat through your bot account.",
    ),
    SectionSpec("chat", "Chat feed", 2, ChatSettings, description="Bot messages and which events show in the feed."),
    SectionSpec(
        "notifications", "Notifications", 7, NotificationSettings,
        description=(
            "A sound or Windows notification for the events you pick, on the devices where you turn them on with "
            "the bell at the top. Events hidden from the feed don't notify."
        ),
    ),
    SectionSpec("obs", "OBS", 4, ObsSettings, description="obs-websocket connection, mic source and stats warnings."),
    SectionSpec(
        "touchportal", "Touch Portal", 5, TouchPortalSettings,
        description="The Touch Portal plugin: connection, published states and event thresholds.",
    ),
    SectionSpec(
        "automations", "Automations", 7, AutomationsSettings,
        description=(
            "When something happens on stream, do something: switch a scene, run a Streamer.bot action, "
            "fire a Touch Portal event and more."
        ),
    ),
    SectionSpec(
        "deck", "Deck buttons", 7, DeckSettings,
        description=(
            "Buttons for your tablet: play a sound on stream, send a chat message, run a Streamer.bot action, "
            "switch a scene or show and hide a source. Show them in a Touch Portal web view at /tp/actions."
        ),
    ),
    SectionSpec(
        "transcription",
        "Transcription",
        3,
        TranscriptionSettings,
        description="Voice transcription on your GPU, and transcript text files.",
    ),
    SectionSpec(
        "data", "Data", 1, DataSettings, description="Retention, backups and export defaults."
    ),
    SectionSpec(
        "server",
        "Server and access",
        1,
        ServerSettings,
        description="Address, LAN access, startup and logs.",
        bootstrap_fields=frozenset({"host", "port"}),
    ),
    SectionSpec("wizard", "First-run wizard", 1, WizardState, hidden=True),
]

SECTIONS_BY_ID: dict[str, SectionSpec] = {s.id: s for s in SECTIONS}


def describe_fields(model: type[SectionModel]) -> list[dict[str, Any]]:
    """Simple field descriptors the settings page renders as a form."""
    out: list[dict[str, Any]] = []
    for name, field in model.model_fields.items():
        extra = field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
        if extra.get("hidden"):
            continue

        annotation: Any = field.annotation
        nullable = False
        if get_origin(annotation) in (Union, types.UnionType):
            args = get_args(annotation)
            non_null = [a for a in args if a is not type(None)]
            nullable = len(non_null) < len(args)
            annotation = non_null[0]

        options: list[Any] | None = None
        if get_origin(annotation) is Literal:
            kind = "enum"
            options = list(get_args(annotation))
        elif annotation is bool:
            kind = "bool"
        elif annotation is int:
            kind = "int"
        elif annotation is float:
            kind = "number"
        elif annotation is str:
            kind = "str"
        else:
            kind = "json"

        minimum = maximum = None
        for m in field.metadata:
            if isinstance(m, annotated_types.Ge):
                minimum = m.ge
            elif isinstance(m, annotated_types.Le):
                maximum = m.le

        out.append(
            {
                "name": name,
                "type": kind,
                "nullable": nullable,
                "options": options,
                "labels": extra.get("labels"),
                "min": minimum,
                "max": maximum,
                "title": field.title or name,
                "description": field.description,
                "apply": extra.get("apply", "live"),
                "default": field.get_default(call_default_factory=True),
            }
        )
    return out
