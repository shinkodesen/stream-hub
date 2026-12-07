"""The Touch Portal plugin description (``entry.tp``) and its ``.tpp`` package.

One source of truth for every id the plugin uses: the connector reads the
same constants when it handles actions and sends states, so the generated
``entry.tp`` always matches what the hub does.

Format: Touch Portal plugin API (https://www.touch-portal.com/api/), using
``api: 10`` because the events carry local states (API 10). Actions use the
API 7 ``lines`` format. The plugin has **no start command**: Stream Hub runs
on its own and connects to Touch Portal as the plugin client, so Touch Portal
has nothing to launch. A ``.tpp`` is a zip holding one folder with
``entry.tp`` (and here an icon) in it.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any

from ..status import PLANNED_CONNECTORS

PLUGIN_ID = "stream_hub"
PLUGIN_NAME = "Stream Hub"
PLUGIN_FOLDER = "StreamHub"  # no spaces: Touch Portal stores the plugin under this folder name
ENTRY_VERSION = 2  # bump when actions, states or events change
API_VERSION = 10
TPP_NAME = "StreamHub.tpp"
STATUS_SETTING = "Stream Hub status"  # read-only plugin setting the hub fills in with settingUpdate

P = f"{PLUGIN_ID}."

# ----- actions and their data fields ------------------------------------------

A_SCENE = P + "obs.scene"
D_SCENE = A_SCENE + ".name"
A_SOURCE = P + "obs.source"
D_SOURCE_NAME = A_SOURCE + ".name"
D_SOURCE_SCENE = A_SOURCE + ".scene"
D_SOURCE_MODE = A_SOURCE + ".mode"
A_MUTE = P + "obs.mute"
D_MUTE_INPUT = A_MUTE + ".input"
D_MUTE_MODE = A_MUTE + ".mode"
A_STREAM = P + "obs.stream"
D_STREAM_MODE = A_STREAM + ".mode"
A_RECORD = P + "obs.record"
D_RECORD_MODE = A_RECORD + ".mode"
A_REPLAY = P + "obs.replay"
A_CHAT = P + "chat.send"
D_CHAT_TEXT = A_CHAT + ".text"
D_CHAT_TARGET = A_CHAT + ".target"
A_SB_ACTION = P + "sb.action"
D_SB_ACTION = A_SB_ACTION + ".name"
D_SB_INPUT = A_SB_ACTION + ".input"
A_MARK = P + "marker"
D_MARK_LABEL = A_MARK + ".label"

CURRENT_SCENE = "(current scene)"
MICROPHONE = "(microphone)"
VISIBILITY_MODES = {"Toggle": None, "Show": True, "Hide": False}
MUTE_MODES = {"Toggle": None, "Mute": True, "Unmute": False}
OUTPUT_MODES = {"Toggle": "toggle", "Start": "start", "Stop": "stop"}
CHAT_TARGETS = {"All live platforms": "live", "Twitch": "twitch", "YouTube": "youtube"}

# ----- states -------------------------------------------------------------------

GROUP_EVENTS = "Stream Hub: last events"
GROUP_SESSION = "Stream Hub: this stream"
GROUP_LIVE = "Stream Hub: live"
GROUP_OBS = "Stream Hub: OBS"
GROUP_HEALTH = "Stream Hub: health"
GROUP_AUTOMATIONS = "Stream Hub: automations"

LIVE, OFFLINE = "Live", "Offline"
MUTED, UNMUTED, UNKNOWN = "Muted", "Unmuted", "Unknown"
ON, OFF = "On", "Off"
HEALTH_VALUES = ["connected", "connecting", "disconnected", "error", "disabled", "unavailable"]


@dataclass(frozen=True)
class StateDef:
    id: str
    desc: str
    default: str
    group: str
    publish: str  # the TouchPortalSettings switch that controls it
    choices: list[str] = field(default_factory=list)


S_LAST_FOLLOWER = P + "last_follower"
S_LAST_SUBSCRIBER = P + "last_subscriber"
S_LAST_RAIDER = P + "last_raider"
S_LAST_RAID_VIEWERS = P + "last_raid_viewers"
S_SESSION_FOLLOWS = P + "session_follows"
S_SESSION_SUBS = P + "session_subs"
S_SESSION_MEMBERS = P + "session_members"
S_TWITCH_LIVE = P + "twitch_live"
S_YOUTUBE_LIVE = P + "youtube_live"
S_OBS_SCENE = P + "obs_scene"
S_MIC_MUTED = P + "mic_muted"
S_OBS_STREAMING = P + "obs_streaming"
S_OBS_RECORDING = P + "obs_recording"
S_HEALTH_SUMMARY = P + "health"
S_LAST_ERROR = P + "last_error"
S_LAST_AUTOMATION = P + "last_automation"

HEALTH_CONNECTORS = [(name, label) for name, label, _ in PLANNED_CONNECTORS if name != "touchportal"]


def health_state_id(connector: str) -> str:
    return f"{P}health.{connector}"


STATES: list[StateDef] = [
    StateDef(S_LAST_FOLLOWER, "Last follower", "", GROUP_EVENTS, "publish_last_events"),
    StateDef(S_LAST_SUBSCRIBER, "Last subscriber (or sub gifter)", "", GROUP_EVENTS, "publish_last_events"),
    StateDef(S_LAST_RAIDER, "Last raider", "", GROUP_EVENTS, "publish_last_events"),
    StateDef(S_LAST_RAID_VIEWERS, "Last raid viewer count", "0", GROUP_EVENTS, "publish_last_events"),
    StateDef(S_SESSION_FOLLOWS, "Follows this stream", "0", GROUP_SESSION, "publish_session_counts"),
    StateDef(S_SESSION_SUBS, "Subs this stream (new, resubs and gifted)", "0", GROUP_SESSION, "publish_session_counts"),
    StateDef(S_SESSION_MEMBERS, "YouTube members this stream (new and gifted)", "0", GROUP_SESSION,
             "publish_session_counts"),
    StateDef(S_TWITCH_LIVE, "Twitch live", OFFLINE, GROUP_LIVE, "publish_live", [LIVE, OFFLINE]),
    StateDef(S_YOUTUBE_LIVE, "YouTube live", OFFLINE, GROUP_LIVE, "publish_live", [LIVE, OFFLINE]),
    StateDef(S_OBS_SCENE, "OBS current scene", "", GROUP_OBS, "publish_obs"),
    StateDef(S_MIC_MUTED, "Mic muted", UNKNOWN, GROUP_OBS, "publish_obs", [MUTED, UNMUTED, UNKNOWN]),
    StateDef(S_OBS_STREAMING, "OBS streaming", OFF, GROUP_OBS, "publish_obs", [ON, OFF]),
    StateDef(S_OBS_RECORDING, "OBS recording", OFF, GROUP_OBS, "publish_obs", [ON, OFF]),
    StateDef(S_HEALTH_SUMMARY, "Connector health summary (OK, or what's wrong)", "OK", GROUP_HEALTH, "publish_health"),
    *[
        StateDef(health_state_id(name), f"{label} connection", "unavailable", GROUP_HEALTH, "publish_health",
                 HEALTH_VALUES)
        for name, label in HEALTH_CONNECTORS
    ],
    # Always published: the reason the last button press didn't work, or empty.
    StateDef(S_LAST_ERROR, "Last action error (empty when the last action worked)", "", GROUP_HEALTH, ""),
    # Always published: set by automation rules whose action is "Fire the Touch Portal event".
    StateDef(S_LAST_AUTOMATION, "Last automation rule fired", "", GROUP_AUTOMATIONS, ""),
]
STATES_BY_ID = {s.id: s for s in STATES}

# ----- events (fired with triggerEvent, carrying local states) -------------------


@dataclass(frozen=True)
class EventDef:
    id: str
    name: str
    format: str
    state: str  # valueStateId: the global state most related to the event
    local: list[tuple[str, str]]  # (local state id, name)


E_RAID = P + "event.raid"
E_GIFT_BOMB = P + "event.gift_bomb"
E_SUPERCHAT = P + "event.superchat"
E_WENT_LIVE = P + "event.went_live"
E_WENT_OFFLINE = P + "event.went_offline"
E_AUTOMATION = P + "event.automation"

EVENTS: list[EventDef] = [
    EventDef(E_RAID, "Raid received", "When a raid comes in", S_LAST_RAIDER, [
        (E_RAID + ".raider", "Raider"), (E_RAID + ".viewers", "Raid viewers"), (E_RAID + ".platform", "Raid platform"),
    ]),
    EventDef(E_GIFT_BOMB, "Gift bomb", "When someone gifts at least the set number of subs or memberships",
             S_LAST_SUBSCRIBER, [
        (E_GIFT_BOMB + ".gifter", "Gifter"), (E_GIFT_BOMB + ".count", "Gift count"),
        (E_GIFT_BOMB + ".platform", "Gift platform"),
    ]),
    EventDef(E_SUPERCHAT, "Super Chat", "When a Super Chat of at least the set amount comes in", S_LAST_SUBSCRIBER, [
        (E_SUPERCHAT + ".user", "Super Chat sender"), (E_SUPERCHAT + ".amount", "Super Chat amount"),
        (E_SUPERCHAT + ".display", "Super Chat amount with currency"),
        (E_SUPERCHAT + ".currency", "Super Chat currency"), (E_SUPERCHAT + ".message", "Super Chat message"),
    ]),
    EventDef(E_WENT_LIVE, "Platform went live", "When Twitch or YouTube goes live", S_TWITCH_LIVE, [
        (E_WENT_LIVE + ".platform", "Platform that went live"),
    ]),
    EventDef(E_WENT_OFFLINE, "Platform went offline", "When Twitch or YouTube goes offline", S_TWITCH_LIVE, [
        (E_WENT_OFFLINE + ".platform", "Platform that went offline"),
    ]),
    EventDef(E_AUTOMATION, "Automation rule fired",
             "When a Stream Hub automation rule with the Touch Portal action runs", S_LAST_AUTOMATION, [
        (E_AUTOMATION + ".rule", "Automation rule name"), (E_AUTOMATION + ".trigger", "Automation trigger"),
        (E_AUTOMATION + ".user", "Automation user"), (E_AUTOMATION + ".platform", "Automation platform"),
        (E_AUTOMATION + ".amount", "Automation amount"),
    ]),
]

# ----- entry.tp ------------------------------------------------------------------


def _line(text: str) -> dict[str, Any]:
    return {"action": [{"language": "default", "data": [{"lineFormat": text}]}]}


def _choice(id_: str, choices: list[str], default: str | None = None) -> dict[str, Any]:
    return {"id": id_, "type": "choice", "default": default if default is not None else (choices[0] if choices else ""),
            "valueChoices": choices}


def _text(id_: str, default: str = "") -> dict[str, Any]:
    return {"id": id_, "type": "text", "default": default}


def _action(id_: str, name: str, line: str, data: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": id_, "name": name, "type": "communicate", "lines": _line(line), "data": data}


def actions() -> list[dict[str, Any]]:
    return [
        _action(A_SCENE, "Switch OBS scene", f"Switch OBS to the scene {{${D_SCENE}$}}", [_choice(D_SCENE, [])]),
        _action(
            A_SOURCE, "Show, hide or toggle an OBS source",
            f"{{${D_SOURCE_MODE}$}} the source {{${D_SOURCE_NAME}$}} in {{${D_SOURCE_SCENE}$}}",
            [_choice(D_SOURCE_MODE, list(VISIBILITY_MODES)), _choice(D_SOURCE_NAME, []),
             _choice(D_SOURCE_SCENE, [CURRENT_SCENE])],
        ),
        _action(
            A_MUTE, "Mute or unmute the mic", f"{{${D_MUTE_MODE}$}} {{${D_MUTE_INPUT}$}}",
            [_choice(D_MUTE_MODE, list(MUTE_MODES)), _choice(D_MUTE_INPUT, [MICROPHONE])],
        ),
        _action(A_STREAM, "Start or stop the stream", f"{{${D_STREAM_MODE}$}} streaming in OBS",
                [_choice(D_STREAM_MODE, list(OUTPUT_MODES))]),
        _action(A_RECORD, "Start or stop recording", f"{{${D_RECORD_MODE}$}} recording in OBS",
                [_choice(D_RECORD_MODE, list(OUTPUT_MODES))]),
        _action(A_REPLAY, "Save the replay buffer", "Save the OBS replay buffer", []),
        _action(
            A_CHAT, "Send chat as the bot (Streamer.bot)", f"Send {{${D_CHAT_TEXT}$}} to {{${D_CHAT_TARGET}$}}",
            [_text(D_CHAT_TEXT), _choice(D_CHAT_TARGET, list(CHAT_TARGETS))],
        ),
        _action(
            A_SB_ACTION, "Run a Streamer.bot action",
            f"Run the Streamer.bot action {{${D_SB_ACTION}$}} with input {{${D_SB_INPUT}$}}",
            [_choice(D_SB_ACTION, []), _text(D_SB_INPUT)],
        ),
        _action(A_MARK, "Mark a timestamp", f"Mark this moment on the timeline as {{${D_MARK_LABEL}$}}",
                [_text(D_MARK_LABEL)]),
    ]


def states() -> list[dict[str, Any]]:
    out = []
    for s in STATES:
        state: dict[str, Any] = {"id": s.id, "type": "choice" if s.choices else "text", "desc": s.desc,
                                 "default": s.default, "parentGroup": s.group}
        if s.choices:
            state["valueChoices"] = s.choices
        out.append(state)
    return out


def events() -> list[dict[str, Any]]:
    return [
        {
            "id": e.id,
            "name": e.name,
            "format": e.format,
            "type": "communicate",
            "valueType": "choice",
            "valueChoices": [],
            "valueStateId": e.state,
            "localstates": [{"id": i, "name": n} for i, n in e.local],
        }
        for e in EVENTS
    ]


def build_entry() -> dict[str, Any]:
    """The entry.tp document. Deliberately no plugin_start_cmd: see the module docstring."""
    return {
        "api": API_VERSION,
        "version": ENTRY_VERSION,
        "name": PLUGIN_NAME,
        "id": PLUGIN_ID,
        "configuration": {"colorDark": "#3b2f6b", "colorLight": "#7a64d8", "parentCategory": "streaming"},
        "settingsDescription": (
            "Stream Hub runs on its own and connects to Touch Portal by itself, so there's nothing to start here. "
            "Turn on Touch Portal in Stream Hub's settings."
        ),
        "settings": [
            {"name": STATUS_SETTING, "type": "text", "default": "Waiting for Stream Hub to connect", "readOnly": True},
        ],
        "categories": [
            {
                "id": P + "main",
                "name": PLUGIN_NAME,
                "imagepath": f"%TP_PLUGIN_FOLDER%{PLUGIN_FOLDER}/icon.png",
                "actions": actions(),
                "events": events(),
                "states": states(),
            }
        ],
    }


def entry_json() -> str:
    return json.dumps(build_entry(), indent=2, ensure_ascii=False) + "\n"


def _icon_png(size: int = 24) -> bytes:
    """A small rounded purple square, so the category has its own icon."""
    rows = []
    for y in range(size):
        row = bytearray([0])  # filter: none
        for x in range(size):
            corner = min(x, size - 1 - x) + min(y, size - 1 - y) < 3
            row += bytes((0, 0, 0, 0)) if corner else bytes((0x7A, 0x64, 0xD8, 0xFF))
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def build_tpp() -> bytes:
    """The importable plugin: a zip with one folder holding entry.tp and the icon."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{PLUGIN_FOLDER}/entry.tp", entry_json())
        zf.writestr(f"{PLUGIN_FOLDER}/icon.png", _icon_png())
    return buf.getvalue()
