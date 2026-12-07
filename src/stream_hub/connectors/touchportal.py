"""Touch Portal plugin connection.

Touch Portal desktop listens on ``127.0.0.1:12136`` for plugins. The hub
connects as the client for the plugin ``stream_hub`` (the ``.tpp`` from the
settings page must be imported first). The protocol is newline-delimited JSON
in UTF-8 (https://www.touch-portal.com/api/, "Communication"):

- out ``{"type":"pair","id":"stream_hub"}``; in ``{"type":"info", tpVersionString, sdkVersion, pluginVersion, settings}``
- in  ``action`` / ``down`` / ``up``: ``{pluginId, actionId, data: [{id, value}]}``
- in  ``listChange`` (an action's dropdown changed), ``settings``, ``broadcast``, ``closePlugin``
- out ``stateUpdate {id, value}``, ``choiceUpdate {id, value: [..], instanceId?}``,
  ``triggerEvent {eventId, states: {local state id: text}}`` (API 7, local states API 10),
  ``settingUpdate {name, value}``

The plugin's ``entry.tp`` has no start command because the hub runs on its
own, so Touch Portal never launches or stops it. If Touch Portal isn't running
the connector checks again quietly every ``reconnect_seconds``. If Touch
Portal sends ``closePlugin`` (it's stopping the plugin) the connector
disconnects and stays off until Reconnect is pressed, the settings change, or
Stream Hub restarts.

Outgoing messages go through a bounded queue and a single writer task with a
write timeout, so a stuck Touch Portal never blocks the event bus, and
``stop()`` only has to cancel tasks and close the socket.

``STREAM_HUB_TOUCHPORTAL_ADDR`` (``host:port``) overrides the address (used by the tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from .. import __version__
from ..commands import CommandError
from ..models import ConnectorState, EventKind, HubEvent, Platform
from ..obs_commands import ObsCommandError
from ..touchportal import entry as tp
from .base import Connector

if TYPE_CHECKING:
    from ..app import Hub

ADDR_ENV = "STREAM_HUB_TOUCHPORTAL_ADDR"
CONNECT_TIMEOUT_SECONDS = 5.0
HANDSHAKE_TIMEOUT_SECONDS = 5.0
WRITE_TIMEOUT_SECONDS = 5.0
ACTION_TIMEOUT_SECONDS = 30.0
CLOSE_TIMEOUT_SECONDS = 1.0
MAX_LINE_BYTES = 1 << 20
OUTBOX_SIZE = 2000

RECONNECT_FIELDS = frozenset({"enabled", "host", "port"})
EVENT_STATE_KINDS = frozenset({
    EventKind.FOLLOW, EventKind.SUBSCRIBE, EventKind.RESUB, EventKind.GIFT_SUBS, EventKind.RAID,
    EventKind.MEMBER, EventKind.GIFT_MEMBERS,
})
PLATFORM_LABELS = {
    Platform.TWITCH: "Twitch", Platform.YOUTUBE: "YouTube", Platform.YOUTUBE_VERTICAL: "YouTube (vertical)",
}
PROBLEM_STATES = {ConnectorState.ERROR.value, ConnectorState.DISCONNECTED.value, ConnectorState.CONNECTING.value}


class TouchPortalConnector(Connector):
    name = "touchportal"

    def __init__(self, hub: Hub) -> None:
        super().__init__(hub.bus, hub.status)
        self.hub = hub
        self.settings = hub.settings
        self._ready = False
        self._outbox: asyncio.Queue[str] | None = None
        self._action_tasks: set[asyncio.Task[None]] = set()
        self._sent_states: dict[str, str] = {}
        self._sent_choices: dict[str, list[str]] = {}
        self._live_known: dict[Platform, bool] = {}
        self._outbox_full_logged = False
        self.paused = False  # Touch Portal sent closePlugin
        self.info: dict[str, Any] = {}
        self.tp_settings: dict[str, Any] = {}
        self.bus.on_notice("settings.changed", self._on_settings_changed_tp)
        self.bus.on_notice("obs", self._on_obs)
        self.bus.on_notice("status", self._on_status)
        self.bus.on_notice("live_state", self._on_live_state)

    # ----- configuration ----------------------------------------------------

    @property
    def address(self) -> tuple[str, int]:
        override = os.environ.get(ADDR_ENV)
        if override:
            host, _, port = override.rpartition(":")
            return host.strip("[]") or "127.0.0.1", int(port)
        cfg = self.settings.touchportal
        return cfg.host, cfg.port

    @property
    def address_text(self) -> str:
        host, port = self.address
        return f"{host}:{port}"

    @property
    def is_connected(self) -> bool:
        return self._ready

    def configured(self) -> str | None:
        if not self.settings.touchportal.enabled:
            return "Turned off in Settings, Touch Portal"
        return None

    async def start(self) -> None:
        # What's live right now, so "went live" only fires on a real change.
        self._live_known = {p: True for p in self.hub.sessions.live}
        await super().start()

    async def restart(self) -> None:
        self.paused = False
        await super().restart()

    def detail(self) -> str:
        version = self.info.get("tpVersionString")
        sdk = self.info.get("sdkVersion")
        text = f"Connected to Touch Portal {version}" if version else "Connected to Touch Portal"
        if isinstance(sdk, int) and sdk < tp.API_VERSION:
            text += f". Its plugin API ({sdk}) is older than {tp.API_VERSION}, so events may not work: update Touch Portal"
        plugin_version = self.info.get("pluginVersion")
        if isinstance(plugin_version, int) and plugin_version < tp.ENTRY_VERSION:
            text += ". The installed plugin is out of date: import the new .tpp from Settings, Touch Portal"
        return text

    def snapshot(self) -> dict[str, Any]:
        return {
            "connected": self._ready,
            "paused": self.paused,
            "address": self.address_text,
            "plugin_id": tp.PLUGIN_ID,
            "plugin_version": tp.ENTRY_VERSION,
            "api_version": tp.API_VERSION,
            "touchportal_version": self.info.get("tpVersionString") if self._ready else None,
            "touchportal_api": self.info.get("sdkVersion") if self._ready else None,
            "installed_plugin_version": self.info.get("pluginVersion") if self._ready else None,
            "states": dict(self._sent_states) if self._ready else {},
        }

    # ----- connection -------------------------------------------------------

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Connect, waiting quietly while nothing is listening (Touch Portal closed)."""
        announced: int | None = None
        while True:
            host, port = self.address
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(host, port, limit=MAX_LINE_BYTES), timeout=CONNECT_TIMEOUT_SECONDS
                )
            except (OSError, TimeoutError):
                seconds = self.settings.touchportal.reconnect_seconds
                if announced is None:
                    self.log.info("Touch Portal isn't reachable at %s:%s; checking quietly", host, port)
                if announced != seconds:
                    announced = seconds
                    await self.status.set(
                        self.name, ConnectorState.DISCONNECTED,
                        f"Touch Portal isn't running. Checking every {seconds}s",
                    )
                await asyncio.sleep(seconds)

    async def run(self) -> None:
        reader, writer = await self._open()
        try:
            await self._session(reader, writer)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=CLOSE_TIMEOUT_SECONDS)
        if self.paused:
            self.log.info("Touch Portal closed the plugin; staying disconnected until asked to reconnect")
            await self.status.set(
                self.name, ConnectorState.DISABLED,
                "Touch Portal stopped the plugin. Press Reconnect in Settings, Touch Portal to connect again",
            )
            await asyncio.Event().wait()  # idle until stop() or restart() cancels us

    async def _session(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await self.status.set(self.name, ConnectorState.CONNECTING, "Pairing with Touch Portal")
        writer.write(_line({"type": "pair", "id": tp.PLUGIN_ID}))
        try:
            await asyncio.wait_for(writer.drain(), timeout=WRITE_TIMEOUT_SECONDS)
            self.info = await asyncio.wait_for(self._wait_info(reader), timeout=HANDSHAKE_TIMEOUT_SECONDS)
        except TimeoutError:
            raise ConnectionError(
                "Touch Portal didn't answer. Is the Stream Hub plugin imported? Download it from Settings, Touch Portal"
            ) from None
        self._apply_tp_settings(self.info.get("settings"))

        outbox: asyncio.Queue[str] = asyncio.Queue(maxsize=OUTBOX_SIZE)
        self._outbox = outbox
        self._outbox_full_logged = False
        self._sent_states.clear()
        self._sent_choices.clear()
        writer_task = asyncio.create_task(self._write_loop(writer, outbox), name="touchportal-writer")
        reader_task: asyncio.Task[None] | None = None
        try:
            self._ready = True
            await self.connected(self.detail())
            await self._publish_all()
            reader_task = asyncio.create_task(self._read_loop(reader), name="touchportal-reader")
            done, _ = await asyncio.wait({writer_task, reader_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()  # raise the reason the connection ended, if any
        finally:
            self._ready = False
            self._outbox = None
            tasks = [t for t in (writer_task, reader_task, *self._action_tasks) if t is not None]
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            self._action_tasks.clear()

    async def _wait_info(self, reader: asyncio.StreamReader) -> dict[str, Any]:
        while True:
            msg = await self._read_message(reader)
            if msg.get("type") == "info":
                return msg

    async def _read_message(self, reader: asyncio.StreamReader) -> dict[str, Any]:
        while True:
            try:
                raw = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                raise ConnectionError("Touch Portal sent a message that was too long") from None
            if not raw:
                raise ConnectionError("Touch Portal closed the connection")
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(msg, dict):
                return msg

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        while True:
            msg = await self._read_message(reader)
            kind = msg.get("type")
            if kind in ("action", "down"):
                self._spawn(self._run_action(msg))
            elif kind == "listChange":
                self._on_list_change(msg)
            elif kind == "settings":
                self._apply_tp_settings(msg.get("values"))
            elif kind == "closePlugin":
                if msg.get("pluginId") in (None, tp.PLUGIN_ID):
                    self.paused = True
                    return
            elif kind == "broadcast":
                self.log.debug("Touch Portal broadcast: %s", msg.get("event"))
            # "up" (hold released) and anything newer are ignored.

    async def _write_loop(self, writer: asyncio.StreamWriter, outbox: asyncio.Queue[str]) -> None:
        while True:
            line = await outbox.get()
            writer.write(line.encode("utf-8"))
            try:
                await asyncio.wait_for(writer.drain(), timeout=WRITE_TIMEOUT_SECONDS)
            except TimeoutError:
                raise ConnectionError("Touch Portal stopped reading messages") from None

    def _send(self, message: dict[str, Any]) -> bool:
        outbox = self._outbox
        if outbox is None or not self._ready:
            return False
        try:
            outbox.put_nowait(json.dumps(message, ensure_ascii=False) + "\n")
        except asyncio.QueueFull:
            if not self._outbox_full_logged:
                self._outbox_full_logged = True
                self.log.warning("Touch Portal isn't keeping up; dropping updates")
            return False
        return True

    def _apply_tp_settings(self, values: Any) -> None:
        """Touch Portal sends settings as a list of one-key objects."""
        if isinstance(values, list):
            for item in values:
                if isinstance(item, dict):
                    self.tp_settings.update(item)

    # ----- actions ----------------------------------------------------------

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._action_tasks.add(task)
        task.add_done_callback(self._action_tasks.discard)

    async def _run_action(self, msg: dict[str, Any]) -> None:
        action_id = str(msg.get("actionId") or "")
        data = {
            str(d.get("id")): d.get("value")
            for d in msg.get("data") or []
            if isinstance(d, dict)
        }
        try:
            await asyncio.wait_for(self.perform(action_id, data), timeout=ACTION_TIMEOUT_SECONDS)
        except (ObsCommandError, CommandError) as exc:
            self.log.info("Touch Portal action %s didn't work: %s", action_id, exc.message)
            self._set_state(tp.S_LAST_ERROR, exc.message)
            return
        except TimeoutError:
            self._set_state(tp.S_LAST_ERROR, "That took too long")
            return
        except Exception as exc:  # noqa: BLE001 - one bad press mustn't drop the connection
            self.log.exception("Touch Portal action %s failed", action_id)
            self._set_state(tp.S_LAST_ERROR, str(exc) or exc.__class__.__name__)
            return
        self._set_state(tp.S_LAST_ERROR, "")

    async def perform(self, action_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Run one plugin action. Raises ObsCommandError or CommandError with a message for the user."""
        handler = self._actions().get(action_id)
        if handler is None:
            raise CommandError(404, f"Unknown action {action_id}. Import the latest plugin from Settings, Touch Portal.")
        return await handler(data)

    def _actions(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]]:
        obs, cmd = self.hub.obs_commands, self.hub.commands

        def text(data: dict[str, Any], key: str) -> str:
            value = data.get(key)
            return "" if value is None else str(value).strip()

        def optional(value: str, placeholder: str) -> str | None:
            return None if not value or value == placeholder else value

        async def scene(d: dict[str, Any]) -> dict[str, Any]:
            return await obs.set_scene(text(d, tp.D_SCENE))

        async def source(d: dict[str, Any]) -> dict[str, Any]:
            name = text(d, tp.D_SOURCE_NAME)
            if not name:
                raise CommandError(422, "Pick the source to show or hide")
            return await obs.set_source_visible(
                name, optional(text(d, tp.D_SOURCE_SCENE), tp.CURRENT_SCENE),
                tp.VISIBILITY_MODES.get(text(d, tp.D_SOURCE_MODE)),
            )

        async def mute(d: dict[str, Any]) -> dict[str, Any]:
            return await obs.set_mute(
                optional(text(d, tp.D_MUTE_INPUT), tp.MICROPHONE), tp.MUTE_MODES.get(text(d, tp.D_MUTE_MODE))
            )

        async def stream(d: dict[str, Any]) -> dict[str, Any]:
            return await obs.stream(tp.OUTPUT_MODES.get(text(d, tp.D_STREAM_MODE), "toggle"))  # type: ignore[arg-type]

        async def record(d: dict[str, Any]) -> dict[str, Any]:
            return await obs.record(tp.OUTPUT_MODES.get(text(d, tp.D_RECORD_MODE), "toggle"))  # type: ignore[arg-type]

        async def replay(_: dict[str, Any]) -> dict[str, Any]:
            return await obs.save_replay()

        async def chat(d: dict[str, Any]) -> dict[str, Any]:
            return await cmd.send_chat(text(d, tp.D_CHAT_TEXT), tp.CHAT_TARGETS.get(text(d, tp.D_CHAT_TARGET)))

        async def sb_action(d: dict[str, Any]) -> dict[str, Any]:
            args: dict[str, Any] = {"source": "touchportal"}
            if text(d, tp.D_SB_INPUT):
                args["input"] = text(d, tp.D_SB_INPUT)
            return await cmd.run_action(name=text(d, tp.D_SB_ACTION), args=args)

        async def mark(d: dict[str, Any]) -> dict[str, Any]:
            return await cmd.mark(text(d, tp.D_MARK_LABEL), source="touchportal")

        return {
            tp.A_SCENE: scene, tp.A_SOURCE: source, tp.A_MUTE: mute, tp.A_STREAM: stream, tp.A_RECORD: record,
            tp.A_REPLAY: replay, tp.A_CHAT: chat, tp.A_SB_ACTION: sb_action, tp.A_MARK: mark,
        }

    def _on_list_change(self, msg: dict[str, Any]) -> None:
        """Picking a scene in the source action narrows its source list to that scene."""
        if msg.get("listId") != tp.D_SOURCE_SCENE or not msg.get("instanceId"):
            return
        scene = str(msg.get("value") or "")
        obs = self.hub.obs
        found = obs.find_scene(scene) if scene and scene != tp.CURRENT_SCENE else None
        names = [i["name"] for i in obs.scene_items.get(found, [])] if found else self._all_sources()
        self._send({"type": "choiceUpdate", "id": tp.D_SOURCE_NAME, "instanceId": msg["instanceId"], "value": names})

    # ----- states, choices and events ---------------------------------------

    def _set_state(self, state_id: str, value: Any) -> None:
        definition = tp.STATES_BY_ID.get(state_id)
        if definition is not None and definition.publish and not getattr(self.settings.touchportal, definition.publish):
            return
        text = "" if value is None else str(value)
        if self._sent_states.get(state_id) == text:
            return
        if self._send({"type": "stateUpdate", "id": state_id, "value": text}):
            self._sent_states[state_id] = text

    def _set_choices(self, data_id: str, values: list[str]) -> None:
        if self._sent_choices.get(data_id) == values:
            return
        if self._send({"type": "choiceUpdate", "id": data_id, "value": values}):
            self._sent_choices[data_id] = list(values)

    def _trigger(self, event_id: str, states: dict[str, Any]) -> None:
        self._send({
            "type": "triggerEvent",
            "eventId": event_id,
            "states": {k: "" if v is None else str(v) for k, v in states.items()},
        })

    def fire_automation(self, rule: str, values: dict[str, str]) -> None:
        """Fire "Automation rule fired" for an automation rule (see automations/engine.py)."""
        if not self._ready:
            raise CommandError(503, "Touch Portal isn't connected")
        self._set_state(tp.S_LAST_AUTOMATION, rule)
        self._trigger(tp.E_AUTOMATION, {f"{tp.E_AUTOMATION}.rule": rule,
                                        **{f"{tp.E_AUTOMATION}.{k}": v for k, v in values.items()}})

    async def _publish_all(self) -> None:
        self._send({
            "type": "settingUpdate",
            "name": tp.STATUS_SETTING,
            "value": f"Connected to Stream Hub {__version__} (dashboard: http://127.0.0.1:{self.hub.bootstrap.port})",
        })
        await self._publish_event_states()
        self._publish_live()
        self._publish_obs()
        self._publish_health()
        self._publish_sb_choices()
        self._set_state(tp.S_LAST_ERROR, "")

    async def _publish_event_states(self) -> None:
        db = self.hub.db
        follower = await db.latest_event([EventKind.FOLLOW.value])
        subscriber = await db.latest_event(
            [EventKind.SUBSCRIBE.value, EventKind.RESUB.value, EventKind.GIFT_SUBS.value]
        )
        raider = await db.latest_event([EventKind.RAID.value])
        self._set_state(tp.S_LAST_FOLLOWER, follower["user_name"] if follower else "")
        self._set_state(tp.S_LAST_SUBSCRIBER, subscriber["user_name"] if subscriber else "")
        self._set_state(tp.S_LAST_RAIDER, raider["user_name"] if raider else "")
        self._set_state(tp.S_LAST_RAID_VIEWERS, (raider["payload"].get("viewers") or 0) if raider else 0)

        session_id = self.hub.sessions.session_id
        totals = await db.session_event_totals(session_id) if session_id is not None else {}

        def events(kind: EventKind) -> int:
            return totals.get(kind.value, {}).get("events", 0)

        def gifted(kind: EventKind) -> int:
            return totals.get(kind.value, {}).get("count", 0)

        self._set_state(tp.S_SESSION_FOLLOWS, events(EventKind.FOLLOW))
        self._set_state(
            tp.S_SESSION_SUBS, events(EventKind.SUBSCRIBE) + events(EventKind.RESUB) + gifted(EventKind.GIFT_SUBS)
        )
        self._set_state(tp.S_SESSION_MEMBERS, events(EventKind.MEMBER) + gifted(EventKind.GIFT_MEMBERS))

    def _publish_live(self) -> None:
        live = self.hub.sessions.live
        self._set_state(tp.S_TWITCH_LIVE, tp.LIVE if Platform.TWITCH in live else tp.OFFLINE)
        youtube = Platform.YOUTUBE in live or Platform.YOUTUBE_VERTICAL in live
        self._set_state(tp.S_YOUTUBE_LIVE, tp.LIVE if youtube else tp.OFFLINE)

    def _all_sources(self) -> list[str]:
        obs = self.hub.obs
        names: list[str] = []
        for scene in obs.scenes:
            for item in obs.scene_items.get(scene, []):
                if item["name"] not in names:
                    names.append(item["name"])
        return names

    def _publish_obs(self) -> None:
        obs = self.hub.obs
        connected = obs.is_connected
        self._set_state(tp.S_OBS_SCENE, (obs.current_scene or "") if connected else "")
        mic = obs.mic_name
        muted = obs.inputs.get(mic, {}).get("muted") if (connected and mic) else None
        self._set_state(tp.S_MIC_MUTED, tp.UNKNOWN if muted is None else (tp.MUTED if muted else tp.UNMUTED))
        self._set_state(tp.S_OBS_STREAMING, tp.ON if connected and obs.stream.get("active") else tp.OFF)
        self._set_state(tp.S_OBS_RECORDING, tp.ON if connected and obs.record.get("active") else tp.OFF)
        if connected:  # keep the last lists while OBS is closed, so buttons can still be edited
            self._set_choices(tp.D_SCENE, list(obs.scenes))
            self._set_choices(tp.D_SOURCE_SCENE, [tp.CURRENT_SCENE, *obs.scenes])
            self._set_choices(tp.D_SOURCE_NAME, self._all_sources())
            self._set_choices(tp.D_MUTE_INPUT, [tp.MICROPHONE, *obs.inputs])

    def _publish_health(self) -> None:
        states = {s["name"]: s for s in self.hub.status.snapshot()}
        problems = []
        for name, label in tp.HEALTH_CONNECTORS:
            state = str(states.get(name, {}).get("state", "unavailable"))
            self._set_state(tp.health_state_id(name), state)
            if state in PROBLEM_STATES:
                problems.append(f"{label}: {state}")
        self._set_state(tp.S_HEALTH_SUMMARY, ", ".join(problems) if problems else "OK")

    def _publish_sb_choices(self) -> None:
        names = [a["name"] for a in self.hub.streamerbot.actions if a.get("enabled", True) and a.get("name")]
        if names or self.hub.streamerbot.is_connected:
            self._set_choices(tp.D_SB_ACTION, names)

    # ----- bus --------------------------------------------------------------

    async def handle_event(self, event: HubEvent) -> None:
        """Bus event handler (registered after the database logger, so stored events are counted)."""
        went: bool | None = None
        if event.kind == EventKind.STREAM_STATE and event.platform in PLATFORM_LABELS:
            live = bool(event.payload.get("live"))
            if self._live_known.get(event.platform, False) != live:
                went = live
            self._live_known[event.platform] = live
        if not self._ready:
            return
        cfg = self.settings.touchportal
        p = event.payload
        user = event.user.display_name if event.user else ""
        platform = PLATFORM_LABELS.get(event.platform, event.platform.value)

        if event.kind in EVENT_STATE_KINDS:
            await self._publish_event_states()
        if went is not None:
            event_id = tp.E_WENT_LIVE if went else tp.E_WENT_OFFLINE
            self._trigger(event_id, {f"{event_id}.platform": platform})
        elif event.kind == EventKind.RAID:
            viewers = _number(p.get("viewers"))
            if viewers >= cfg.raid_min_viewers:
                self._trigger(tp.E_RAID, {
                    f"{tp.E_RAID}.raider": user, f"{tp.E_RAID}.viewers": int(viewers), f"{tp.E_RAID}.platform": platform,
                })
        elif event.kind in (EventKind.GIFT_SUBS, EventKind.GIFT_MEMBERS):
            count = _number(p.get("count"))
            if count >= cfg.gift_bomb_min:
                self._trigger(tp.E_GIFT_BOMB, {
                    f"{tp.E_GIFT_BOMB}.gifter": user, f"{tp.E_GIFT_BOMB}.count": int(count),
                    f"{tp.E_GIFT_BOMB}.platform": platform,
                })
        elif event.kind == EventKind.SUPERCHAT:
            amount = _number(p.get("amount"))
            if amount >= cfg.superchat_min_amount:
                self._trigger(tp.E_SUPERCHAT, {
                    f"{tp.E_SUPERCHAT}.user": user, f"{tp.E_SUPERCHAT}.amount": f"{amount:g}",
                    f"{tp.E_SUPERCHAT}.display": p.get("display") or f"{amount:g}",
                    f"{tp.E_SUPERCHAT}.currency": p.get("currency") or "",
                    f"{tp.E_SUPERCHAT}.message": p.get("message") or "",
                })

    async def _on_settings_changed_tp(self, data: dict[str, Any]) -> None:
        if data.get("section") != "touchportal":
            return
        changed = set(data.get("changed") or ())
        if changed & RECONNECT_FIELDS:
            self.log.info("Touch Portal settings changed; reconnecting")
            self.request_restart()
        elif self._ready and any(name.startswith("publish_") for name in changed):
            self._sent_states.clear()  # re-send everything that's now published
            await self._publish_all()

    async def _on_obs(self, _: dict[str, Any]) -> None:
        if self._ready:
            self._publish_obs()

    async def _on_status(self, data: dict[str, Any]) -> None:
        if not self._ready:
            return
        self._publish_health()
        if data.get("name") == "streamerbot" and data.get("state") == ConnectorState.CONNECTED.value:
            self._publish_sb_choices()

    async def _on_live_state(self, _: dict[str, Any]) -> None:
        if self._ready:
            self._publish_live()
            await self._publish_event_states()  # a new session starts its counts at 0


def _line(message: dict[str, Any]) -> bytes:
    return (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
