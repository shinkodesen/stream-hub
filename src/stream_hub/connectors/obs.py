"""OBS connector: an obs-websocket v5 client written on ``websockets`` directly.

Protocol (https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md):

- op 0 Hello from OBS, with ``authentication: {challenge, salt}`` when a
  password is set:  secret = b64(sha256(password + salt)),
                    auth   = b64(sha256(secret + challenge))
- op 1 Identify (rpcVersion, authentication, eventSubscriptions bitmask)
- op 2 Identified, op 5 Event, op 6 Request, op 7 RequestResponse.
  A wrong password makes OBS close the socket with code 4009.

The connector keeps an in-memory copy of the OBS state (scenes and their
sources, audio inputs and mute, stream, recording and replay buffer) and
broadcasts it on the bus:

- ``obs``:        the whole state, on every change that matters to the dashboard
- ``obs.stats``:  stats and warnings, every ``stats_interval_seconds``

The stream time is counted from when the stream started rather than taken
from OBS's ``outputTimecode``, which is derived from frame counts and can run
several times too fast (e.g. with multitrack "Enhanced Broadcasting"). If OBS
was already streaming when Stream Hub connected, the start is when the
platforms went live, else OBS's reported duration.
- ``obs.meter``:  the mic level, at most 10 times a second

OBS changes don't become feed events: scene switches and mute toggles would
clutter the chat feed, and the stream going live already shows there from the
platforms. Everything OBS shows up in the dashboard's OBS card instead.

While OBS isn't running the connector quietly checks again every
``reconnect_seconds`` without logging each attempt.

``STREAM_HUB_OBS_URL`` overrides the address (used by the tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from ..bus import EventBus
from ..models import ConnectorState, iso, utcnow
from ..secret_store import SecretStore
from ..settings import SettingsService
from ..status import StatusRegistry
from .base import AuthError, Connector
from .streamerbot import auth_response  # same challenge/salt scheme as obs-websocket

REQUEST_TIMEOUT_SECONDS = 5.0
HANDSHAKE_TIMEOUT_SECONDS = 5.0
RPC_VERSION = 1
METER_INTERVAL_SECONDS = 0.1
LOW_DISK_MB = 2048
MIN_FRAMES_FOR_PERCENT = 30

# obs-websocket EventSubscription bits.
SUB_GENERAL = 1 << 0
SUB_SCENES = 1 << 2
SUB_INPUTS = 1 << 3
SUB_TRANSITIONS = 1 << 4
SUB_OUTPUTS = 1 << 6
SUB_SCENE_ITEMS = 1 << 7
SUB_UI = 1 << 10
SUB_INPUT_VOLUME_METERS = 1 << 16  # high volume: every 50 ms
EVENT_SUBSCRIPTIONS = (
    SUB_GENERAL | SUB_SCENES | SUB_INPUTS | SUB_TRANSITIONS | SUB_OUTPUTS | SUB_SCENE_ITEMS | SUB_UI
    | SUB_INPUT_VOLUME_METERS
)

CLOSE_AUTH_FAILED = 4009
CLOSE_UNSUPPORTED_RPC = 4010

# Changes to these settings reconnect; the rest apply live.
RECONNECT_FIELDS = frozenset({"enabled", "host", "port"})


class ObsError(Exception):
    """A request couldn't be made or OBS refused it. The message is shown to the user."""


class ObsRequestError(ObsError):
    def __init__(self, request_type: str, code: int, comment: str | None) -> None:
        self.request_type = request_type
        self.code = code
        self.comment = comment
        super().__init__(comment or f"OBS couldn't do {request_type} (code {code})")


def output_state(raw: str | None, active: bool) -> str:
    """OBS_WEBSOCKET_OUTPUT_STARTED -> "on", ..._RECONNECTING -> "reconnecting", etc."""
    if not raw:
        return "on" if active else "off"
    state = raw.removeprefix("OBS_WEBSOCKET_OUTPUT_").lower()
    return {"started": "on", "resumed": "on", "reconnected": "on", "stopped": "off"}.get(state, state)


def peak_db(levels: list[list[float]]) -> float | None:
    """Loudest channel peak in dBFS from inputLevelsMul ([magnitude, peak, input peak] per channel)."""
    peaks = [ch[1] for ch in levels if isinstance(ch, list) and len(ch) > 1]
    loudest = max(peaks, default=0.0)
    return 20 * math.log10(loudest) if loudest > 0 else None


def _db(mul: Any) -> float | None:
    """A linear level to dBFS, rounded for the wire; None for silence."""
    try:
        value = float(mul)
    except (TypeError, ValueError):
        return None
    return round(20 * math.log10(value), 1) if value > 0 else None


def channel_dbs(levels: list[list[float]]) -> list[list[float | None]]:
    """[magnitude dB, peak dB] for each channel, like OBS's own meters draw them."""
    return [[_db(ch[0]), _db(ch[1])] for ch in levels if isinstance(ch, list) and len(ch) > 1]


def meter_level(db: float | None, floor: float = -60.0) -> float:
    """dBFS to a 0..1 bar position."""
    if db is None:
        return 0.0
    return round(min(1.0, max(0.0, (db - floor) / -floor)), 3)


@dataclass
class FrameSample:
    t: float
    render_skipped: int
    render_total: int
    encode_skipped: int
    encode_total: int
    net_skipped: int | None  # None while not streaming
    net_total: int | None


def window_percent(samples: deque[FrameSample], skipped: str, total: str) -> float | None:
    """Percentage of skipped frames between the oldest and newest sample, or None if too few frames."""
    usable = [s for s in samples if getattr(s, total) is not None]
    if len(usable) < 2:
        return None
    first, last = usable[0], usable[-1]
    d_total = getattr(last, total) - getattr(first, total)
    d_skipped = getattr(last, skipped) - getattr(first, skipped)
    if d_total < MIN_FRAMES_FOR_PERCENT or d_skipped < 0:
        return None
    return round(100.0 * d_skipped / d_total, 2)


class ObsConnector(Connector):
    name = "obs"
    # Not using ``watches``: threshold and mic changes apply live without reconnecting.

    def __init__(
        self,
        bus: EventBus,
        status: StatusRegistry,
        settings: SettingsService,
        secrets: SecretStore,
        live_since: Callable[[], datetime | None] = lambda: None,
    ) -> None:
        super().__init__(bus, status)
        self.settings = settings
        self.secrets = secrets
        self.live_since = live_since  # when the platforms went live, for a stream already running
        self.stream_since: datetime | None = None
        self._ws: ClientConnection | None = None
        self._ready = False  # identified and initial state loaded
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._refresh_wanted: set[tuple[str, str]] = set()
        self._refresher: asyncio.Task[None] | None = None
        self._last_meter = 0.0
        self._samples: deque[FrameSample] = deque()
        self._reset_state()
        bus.on_notice("secret.changed", self._on_secret_changed)
        bus.on_notice("settings.changed", self._on_obs_settings_changed)

    def _reset_state(self) -> None:
        self.obs_version: str | None = None
        self.ws_version: str | None = None
        self.studio_mode = False
        self.current_scene: str | None = None
        self.preview_scene: str | None = None
        self.scenes: list[str] = []  # top of OBS's scene list first
        self.scene_items: dict[str, list[dict[str, Any]]] = {}
        self.inputs: dict[str, dict[str, Any]] = {}  # audio inputs only: {kind, muted, volume_db, volume_mul}
        self.default_mic: str | None = None  # OBS's first Mic/Aux device
        self.stream: dict[str, Any] = {"active": False, "state": "off", "reconnecting": False}
        self.record: dict[str, Any] = {"active": False, "state": "off", "paused": False}
        self.replay: dict[str, Any] = {"available": False, "active": False, "state": "off"}
        self.last_replay: dict[str, Any] | None = None
        self.stats: dict[str, Any] | None = None
        self.warnings: list[dict[str, str]] = []
        self._samples.clear()

    # ----- configuration ----------------------------------------------------

    @property
    def url(self) -> str:
        override = os.environ.get("STREAM_HUB_OBS_URL")
        if override:
            return override
        cfg = self.settings.obs
        return f"ws://{cfg.host}:{cfg.port}"

    @property
    def is_connected(self) -> bool:
        return self._ready

    def configured(self) -> str | None:
        if not self.settings.obs.enabled:
            return "Turned off in Settings, OBS"
        return None

    async def _on_secret_changed(self, data: dict[str, Any]) -> None:
        if data.get("name") == "obs_password":
            self.request_restart()

    async def _on_obs_settings_changed(self, data: dict[str, Any]) -> None:
        if data.get("section") != "obs":
            return
        changed = set(data.get("changed") or ())
        if changed & RECONNECT_FIELDS:
            self.log.info("OBS connection settings changed; reconnecting")
            self.request_restart()
            return
        if "mic_input" in changed or "confirm_stream_controls" in changed:
            await self._publish_state()
        if changed & {"warn_dropped_percent", "warn_render_lag_percent", "warn_encoding_lag_percent",
                      "warn_cpu_percent", "warn_window_seconds"}:
            self._trim_samples()
            self._update_warnings()
            await self._publish_stats()

    # ----- connection -------------------------------------------------------

    async def _open(self) -> ClientConnection:
        """Connect, waiting quietly while nothing is listening (OBS closed)."""
        announced: int | None = None  # the interval last shown in the status
        while True:
            try:
                return await connect(
                    self.url, max_size=2**24, open_timeout=5, close_timeout=1, ping_interval=20, ping_timeout=20
                )
            except (OSError, TimeoutError):
                seconds = self.settings.obs.reconnect_seconds
                if announced is None:
                    self.log.info("OBS isn't reachable at %s; checking quietly", self.url)
                if announced != seconds:
                    announced = seconds
                    await self.status.set(
                        self.name,
                        ConnectorState.DISCONNECTED,
                        f"OBS isn't running, or its WebSocket server is off. Checking every {seconds}s",
                    )
                await asyncio.sleep(seconds)

    async def run(self) -> None:
        ws = await self._open()
        await self.status.set(self.name, ConnectorState.CONNECTING, "Signing in to OBS")
        reader: asyncio.Task[None] | None = None
        stats: asyncio.Task[None] | None = None
        try:
            await self._handshake(ws)
            self._ws = ws
            reader = asyncio.create_task(self._read(ws), name="obs-reader")
            await self._load_all()
            self._ready = True
            await self.connected(self.detail())
            await self._publish_state()
            stats = asyncio.create_task(self._stats_loop(), name="obs-stats")
            await reader
        finally:
            was_ready = self._ready
            self._ws = None
            self._ready = False
            tasks = [t for t in (reader, stats, self._refresher) if t is not None]
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            self._refresher = None
            self._refresh_wanted.clear()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ObsError("OBS disconnected"))
            self._pending.clear()
            with contextlib.suppress(Exception):
                await ws.close()
            self._reset_state()
            if was_ready:
                with contextlib.suppress(Exception):
                    await self._publish_state()
                    await self._publish_stats()

    async def _handshake(self, ws: ClientConnection) -> None:
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=HANDSHAKE_TIMEOUT_SECONDS))
        except TimeoutError:
            raise ConnectionError("OBS didn't say hello. Is that the obs-websocket port?") from None
        except ValueError:
            raise ConnectionError("That doesn't look like OBS's WebSocket server") from None
        if not isinstance(hello, dict) or hello.get("op") != 0:
            raise ConnectionError("That doesn't look like OBS's WebSocket server")
        d = hello.get("d") or {}
        self.ws_version = d.get("obsWebSocketVersion")
        identify: dict[str, Any] = {"rpcVersion": RPC_VERSION, "eventSubscriptions": EVENT_SUBSCRIPTIONS}
        auth = d.get("authentication")
        if auth:
            password = self.secrets.get("obs_password")
            if not password:
                raise AuthError("OBS asks for a password. Enter it in Settings, OBS.")
            identify["authentication"] = auth_response(password, auth.get("salt", ""), auth.get("challenge", ""))
        try:
            await ws.send(json.dumps({"op": 1, "d": identify}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=HANDSHAKE_TIMEOUT_SECONDS))
                if isinstance(msg, dict) and msg.get("op") == 2:
                    return
        except TimeoutError:
            raise ConnectionError("OBS didn't finish signing in") from None
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else None
            if code == CLOSE_AUTH_FAILED:
                raise AuthError("OBS rejected the password. Check it in Settings, OBS.") from None
            if code == CLOSE_UNSUPPORTED_RPC:
                raise AuthError("This OBS is too old or too new for Stream Hub. It needs obs-websocket 5.") from None
            reason = exc.rcvd.reason if exc.rcvd and exc.rcvd.reason else "it closed the connection"
            raise ConnectionError(f"OBS didn't accept the connection: {reason}") from None

    async def _read(self, ws: ClientConnection) -> None:
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                op, d = msg.get("op"), msg.get("d") or {}
                if op == 7:
                    fut = self._pending.pop(str(d.get("requestId")), None)
                    if fut is not None and not fut.done():
                        fut.set_result(d)
                elif op == 5:
                    try:
                        await self._on_event(str(d.get("eventType")), d.get("eventData") or {})
                    except Exception:  # noqa: BLE001 - one bad event mustn't drop the connection
                        self.log.exception("Couldn't handle OBS event %s", d.get("eventType"))
        except ConnectionClosed:
            pass
        raise ConnectionError("OBS closed the connection")

    def detail(self) -> str:
        if self.obs_version and self.ws_version:
            return f"Connected to OBS {self.obs_version} (WebSocket {self.ws_version})"
        return "Connected to OBS"

    # ----- requests ---------------------------------------------------------

    async def request(
        self, request_type: str, data: dict[str, Any] | None = None, timeout: float = REQUEST_TIMEOUT_SECONDS
    ) -> dict[str, Any]:
        ws = self._ws
        if ws is None:
            raise ObsError("OBS isn't connected")
        request_id = uuid4().hex
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        payload: dict[str, Any] = {"requestType": request_type, "requestId": request_id}
        if data:
            payload["requestData"] = data
        try:
            await ws.send(json.dumps({"op": 6, "d": payload}))
            response = await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            raise ObsError(f"OBS didn't answer {request_type}") from None
        except ConnectionClosed:
            raise ObsError("OBS disconnected") from None
        finally:
            self._pending.pop(request_id, None)
        status = response.get("requestStatus") or {}
        if not status.get("result"):
            raise ObsRequestError(request_type, int(status.get("code") or 0), status.get("comment"))
        return response.get("responseData") or {}

    async def _try(self, request_type: str, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """A request whose failure just means "not available" (e.g. no replay buffer configured)."""
        try:
            return await self.request(request_type, data)
        except ObsRequestError:
            return None

    # ----- state loading ----------------------------------------------------

    async def _load_all(self) -> None:
        version = await self.request("GetVersion")
        self.obs_version = version.get("obsVersion")
        self.ws_version = version.get("obsWebSocketVersion") or self.ws_version
        studio = await self._try("GetStudioModeEnabled")
        self.studio_mode = bool(studio and studio.get("studioModeEnabled"))
        await self._load_scenes()
        await self._load_inputs()
        await self._load_outputs()

    async def _load_scenes(self) -> None:
        data = await self.request("GetSceneList")
        scenes = sorted(data.get("scenes") or [], key=lambda s: -int(s.get("sceneIndex", 0)))
        names = [s["sceneName"] for s in scenes if s.get("sceneName")]
        items = await asyncio.gather(*(self._scene_items(name) for name in names))
        # Assigned together so nothing sees scenes without their sources.
        self.scenes, self.scene_items = names, dict(zip(names, items, strict=True))
        self.current_scene = data.get("currentProgramSceneName")
        self.preview_scene = data.get("currentPreviewSceneName") if self.studio_mode else None

    async def _scene_items(self, scene: str) -> list[dict[str, Any]]:
        data = await self._try("GetSceneItemList", {"sceneName": scene})
        if data is None:
            return []
        items = sorted(data.get("sceneItems") or [], key=lambda i: -int(i.get("sceneItemIndex", 0)))
        return [
            {
                "id": i.get("sceneItemId"),
                "name": i.get("sourceName", ""),
                "enabled": bool(i.get("sceneItemEnabled")),
                "kind": i.get("inputKind"),
                "group": bool(i.get("isGroup")),
            }
            for i in items
        ]

    async def _load_inputs(self) -> None:
        data = await self.request("GetInputList")
        listed = [(i.get("inputName"), i.get("unversionedInputKind") or i.get("inputKind")) for i in data.get("inputs") or []]
        listed = [(n, k) for n, k in listed if n]
        mutes = await asyncio.gather(*(self._try("GetInputMute", {"inputName": n}) for n, _ in listed))
        # Inputs without audio refuse GetInputMute, which leaves just the audio ones.
        audio = [(name, kind, m) for (name, kind), m in zip(listed, mutes, strict=True) if m is not None]
        volumes = await asyncio.gather(*(self._try("GetInputVolume", {"inputName": n}) for n, _, _ in audio))
        self.inputs = {
            name: {"kind": kind, "muted": bool(m.get("inputMuted")), **_volume(v)}
            for (name, kind, m), v in zip(audio, volumes, strict=True)
        }
        special = await self._try("GetSpecialInputs") or {}
        self.default_mic = next(
            (special.get(k) for k in ("mic1", "mic2", "mic3", "mic4") if special.get(k) in self.inputs), None
        )

    async def _load_outputs(self) -> None:
        stream = await self._try("GetStreamStatus") or {}
        active = bool(stream.get("outputActive"))
        reconnecting = bool(stream.get("outputReconnecting"))
        if not active:
            self.stream_since = None
        elif self.stream_since is None:
            duration = stream.get("outputDuration")
            self.stream_since = self.live_since() or (
                utcnow() - timedelta(milliseconds=float(duration)) if duration is not None else utcnow()
            )
        self.stream = {
            "active": active,
            "state": "reconnecting" if reconnecting else ("on" if active else "off"),
            "reconnecting": reconnecting,
        }
        record = await self._try("GetRecordStatus") or {}
        active, paused = bool(record.get("outputActive")), bool(record.get("outputPaused"))
        self.record = {"active": active, "state": "paused" if paused else ("on" if active else "off"), "paused": paused}
        replay = await self._try("GetReplayBufferStatus")
        active = bool(replay and replay.get("outputActive"))
        self.replay = {"available": replay is not None, "active": active, "state": "on" if active else "off"}

    def _want(self, what: str, arg: str = "") -> None:
        """Queue a reload. Runs outside the reader, which must stay free to receive the answers."""
        self._refresh_wanted.add((what, arg))
        if self._refresher is None or self._refresher.done():
            self._refresher = asyncio.create_task(self._refresh(), name="obs-refresh")

    async def _refresh(self) -> None:
        while self._refresh_wanted:
            await asyncio.sleep(0.05)  # let a burst of related events arrive
            wanted, self._refresh_wanted = self._refresh_wanted, set()
            try:
                if ("scenes", "") in wanted:
                    await self._load_scenes()
                else:
                    for what, arg in wanted:
                        if what == "items" and arg in self.scene_items:
                            self.scene_items[arg] = await self._scene_items(arg)
                if ("inputs", "") in wanted:
                    await self._load_inputs()
                if ("outputs", "") in wanted:
                    await self._load_outputs()
            except ObsError as exc:
                self.log.debug("Couldn't refresh OBS state: %s", exc)
            await self._publish_state()

    # ----- events -----------------------------------------------------------

    async def _on_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "InputVolumeMeters":
            await self._on_meters(data)
            return
        handler = getattr(self, f"_ev_{kind}", None)
        if handler is not None:
            if await handler(data) is not False:
                await self._publish_state()
        elif kind in ("SceneCreated", "SceneRemoved", "SceneNameChanged", "SceneListChanged"):
            self._want("scenes")
        elif kind in ("InputCreated", "InputRemoved", "InputNameChanged"):
            self._want("inputs")
            if kind != "InputCreated":
                self._want("scenes")  # sources show under their old name until reloaded
        elif kind in ("SceneItemCreated", "SceneItemRemoved", "SceneItemListReindexed"):
            self._want("items", str(data.get("sceneName", "")))

    async def _ev_CurrentProgramSceneChanged(self, data: dict[str, Any]) -> None:
        self.current_scene = data.get("sceneName")

    async def _ev_CurrentPreviewSceneChanged(self, data: dict[str, Any]) -> None:
        self.preview_scene = data.get("sceneName")

    async def _ev_StudioModeStateChanged(self, data: dict[str, Any]) -> None:
        self.studio_mode = bool(data.get("studioModeEnabled"))
        if not self.studio_mode:
            self.preview_scene = None
        else:
            self._want("scenes")  # picks up the preview scene

    async def _ev_StreamStateChanged(self, data: dict[str, Any]) -> None:
        active = bool(data.get("outputActive"))
        state = output_state(data.get("outputState"), active)
        if not active:
            self.stream_since = None
        elif self.stream_since is None:
            self.stream_since = utcnow()
        self.stream = {"active": active, "state": state, "reconnecting": state == "reconnecting"}

    async def _ev_RecordStateChanged(self, data: dict[str, Any]) -> None:
        active = bool(data.get("outputActive"))
        state = output_state(data.get("outputState"), active)
        self.record = {"active": active, "state": state, "paused": state == "paused"}

    async def _ev_ReplayBufferStateChanged(self, data: dict[str, Any]) -> None:
        active = bool(data.get("outputActive"))
        self.replay = {"available": True, "active": active, "state": output_state(data.get("outputState"), active)}

    async def _ev_ReplayBufferSaved(self, data: dict[str, Any]) -> None:
        self.last_replay = {"path": data.get("savedReplayPath"), "ts": iso(utcnow())}
        self.log.info("Replay saved to %s", data.get("savedReplayPath"))

    async def _ev_InputMuteStateChanged(self, data: dict[str, Any]) -> bool:
        name = data.get("inputName")
        if name not in self.inputs:
            self._want("inputs")
            return False
        self.inputs[name]["muted"] = bool(data.get("inputMuted"))
        return True

    async def _ev_InputVolumeChanged(self, data: dict[str, Any]) -> bool:
        name = data.get("inputName")
        if name not in self.inputs:
            self._want("inputs")
            return False
        self.inputs[name].update(_volume(data))
        return True

    async def _ev_SceneItemEnableStateChanged(self, data: dict[str, Any]) -> bool:
        items = self.scene_items.get(str(data.get("sceneName")))
        item = next((i for i in items or () if i["id"] == data.get("sceneItemId")), None)
        if item is None:
            return False  # e.g. a source inside a group, which the dashboard doesn't list
        item["enabled"] = bool(data.get("sceneItemEnabled"))
        return True

    async def _on_meters(self, data: dict[str, Any]) -> None:
        now = time.monotonic()
        if now - self._last_meter < METER_INTERVAL_SECONDS:
            return
        mic = self.mic_name
        entries = [i for i in data.get("inputs") or () if i.get("inputName")]
        if not entries:
            return
        self._last_meter = now
        # Every audio input's level (0..1), for the mixer; the mic's also as the top-level fields.
        levels = {str(i["inputName"]): meter_level(peak_db(i.get("inputLevelsMul") or [])) for i in entries}
        # Per channel (left, right, ...) for the mixer's OBS-style meters.
        channels = {str(i["inputName"]): channel_dbs(i.get("inputLevelsMul") or []) for i in entries}
        entry = next((i for i in entries if i.get("inputName") == mic), None) if mic else None
        db = peak_db(entry.get("inputLevelsMul") or []) if entry else None
        await self.bus.notify(
            "obs.meter",
            {
                "input": mic if entry else None,
                "level": meter_level(db) if entry else 0.0,
                "db": round(db, 1) if db is not None else None,
                "levels": levels,
                "channels": channels,
            },
        )

    # ----- stats ------------------------------------------------------------

    async def _stats_loop(self) -> None:
        while True:
            try:
                await self._poll_stats()
            except ObsError as exc:
                self.log.debug("Couldn't read OBS stats: %s", exc)
            await asyncio.sleep(self.settings.obs.stats_interval_seconds)

    async def _poll_stats(self) -> None:
        data = await self.request("GetStats")
        stream = await self._try("GetStreamStatus") if self.stream["active"] else None
        record = await self._try("GetRecordStatus") if self.record["active"] else None
        sample = FrameSample(
            t=time.monotonic(),
            render_skipped=int(data.get("renderSkippedFrames") or 0),
            render_total=int(data.get("renderTotalFrames") or 0),
            encode_skipped=int(data.get("outputSkippedFrames") or 0),
            encode_total=int(data.get("outputTotalFrames") or 0),
            net_skipped=int(stream.get("outputSkippedFrames") or 0) if stream else None,
            net_total=int(stream.get("outputTotalFrames") or 0) if stream else None,
        )
        last = self._samples[-1] if self._samples else None
        if last is not None and (
            sample.render_total < last.render_total
            or sample.encode_total < last.encode_total
            or (sample.net_total is not None and last.net_total is not None and sample.net_total < last.net_total)
            or (sample.net_total is None) != (last.net_total is None)
        ):
            self._samples.clear()  # counters restarted (stream or recording started/stopped)
        self._samples.append(sample)
        self._trim_samples()
        if stream:
            reconnecting = bool(stream.get("outputReconnecting"))
            if reconnecting != self.stream["reconnecting"]:
                self.stream = {**self.stream, "reconnecting": reconnecting,
                               "state": "reconnecting" if reconnecting else "on"}
                await self._publish_state()
        disk = data.get("availableDiskSpace")
        self.stats = {
            "cpu": round(float(data.get("cpuUsage") or 0), 1),
            "memory_mb": round(float(data.get("memoryUsage") or 0)),
            "fps": round(float(data.get("activeFps") or 0), 1),
            "render_ms": round(float(data.get("averageFrameRenderTime") or 0), 2),
            "disk_mb": round(float(disk)) if disk is not None else None,
            "render_lag_pct": window_percent(self._samples, "render_skipped", "render_total"),
            "encoding_lag_pct": window_percent(self._samples, "encode_skipped", "encode_total"),
            "dropped_pct": window_percent(self._samples, "net_skipped", "net_total"),
            "dropped_frames": sample.net_skipped,
            "stream_timecode": self._stream_timecode(stream),
            "record_timecode": record.get("outputTimecode") if record else None,
        }
        self._update_warnings()
        await self._publish_stats()

    def _stream_timecode(self, stream: dict[str, Any] | None) -> str | None:
        if not stream:
            return None
        if self.stream_since is None:
            return stream.get("outputTimecode")
        return format_timecode(utcnow() - self.stream_since)

    def _trim_samples(self) -> None:
        if not self._samples:
            return
        horizon = self._samples[-1].t - self.settings.obs.warn_window_seconds
        while len(self._samples) > 2 and self._samples[1].t <= horizon:
            self._samples.popleft()

    def _update_warnings(self) -> None:
        self.warnings = compute_warnings(self.stats, self.stream, self.record, self.settings)

    # ----- broadcast --------------------------------------------------------

    @property
    def mic_name(self) -> str | None:
        wanted = self.settings.obs.mic_input.strip()
        if not wanted:
            return self.default_mic
        return self.find_input(wanted) or wanted

    def find_input(self, name: str) -> str | None:
        if name in self.inputs:
            return name
        lower = name.strip().lower()
        return next((n for n in self.inputs if n.lower() == lower), None)

    def find_scene(self, name: str) -> str | None:
        if name in self.scene_items:
            return name
        lower = name.strip().lower()
        return next((n for n in self.scenes if n.lower() == lower), None)

    def state(self) -> dict[str, Any]:
        mic = self.mic_name
        return {
            "connected": self._ready,
            "obs_version": self.obs_version,
            "ws_version": self.ws_version,
            "studio_mode": self.studio_mode,
            "current_scene": self.current_scene,
            "preview_scene": self.preview_scene,
            "scenes": [{"name": n, "items": self.scene_items.get(n, [])} for n in self.scenes],
            "inputs": [{"name": n, **v} for n, v in self.inputs.items()],
            "mic": (
                {"name": mic, "found": mic in self.inputs, "muted": self.inputs.get(mic, {}).get("muted")}
                if mic else None
            ),
            "stream": self.stream,
            "record": self.record,
            "replay": self.replay,
            "last_replay": self.last_replay,
            "prefs": {"confirm_stream_controls": self.settings.obs.confirm_stream_controls},
        }

    def stats_state(self) -> dict[str, Any]:
        return {"stats": self.stats, "warnings": self.warnings}

    def snapshot(self) -> dict[str, Any]:
        return {**self.state(), **self.stats_state()}

    async def _publish_state(self) -> None:
        await self.bus.notify("obs", self.state())

    async def _publish_stats(self) -> None:
        await self.bus.notify("obs.stats", self.stats_state())


def _volume(data: dict[str, Any] | None) -> dict[str, Any]:
    """An input's volume from GetInputVolume or InputVolumeChanged (empty if OBS didn't say)."""
    if not data or data.get("inputVolumeMul") is None:
        return {}
    db = data.get("inputVolumeDb")
    return {
        "volume_mul": float(data["inputVolumeMul"]),
        # OBS reports -inf dB for silence, which JSON can't carry.
        "volume_db": round(float(db), 1) if isinstance(db, (int, float)) and db > -200 else None,
    }


def compute_warnings(
    stats: dict[str, Any] | None, stream: dict[str, Any], record: dict[str, Any], settings: SettingsService
) -> list[dict[str, str]]:
    if not stats:
        return []
    cfg = settings.obs
    window = cfg.warn_window_seconds
    out: list[dict[str, str]] = []
    if stream.get("reconnecting"):
        out.append({"key": "reconnecting", "text": "The stream lost its connection and OBS is reconnecting."})
    dropped = stats.get("dropped_pct")
    if cfg.warn_dropped_percent and dropped is not None and dropped > cfg.warn_dropped_percent:
        out.append({
            "key": "dropped",
            "text": f"Dropping frames: {dropped:g}% in the last {window}s. Check your network or lower the bitrate.",
        })
    render = stats.get("render_lag_pct")
    if cfg.warn_render_lag_percent and render is not None and render > cfg.warn_render_lag_percent:
        out.append({
            "key": "render",
            "text": f"Render lag: {render:g}% of frames missed in the last {window}s. Your GPU is overloaded.",
        })
    encode = stats.get("encoding_lag_pct")
    if cfg.warn_encoding_lag_percent and encode is not None and encode > cfg.warn_encoding_lag_percent:
        out.append({
            "key": "encoding",
            "text": f"Encoding lag: {encode:g}% of frames skipped in the last {window}s. Try a faster encoder preset.",
        })
    cpu = stats.get("cpu")
    if cfg.warn_cpu_percent and cpu is not None and cpu > cfg.warn_cpu_percent:
        out.append({"key": "cpu", "text": f"OBS is using {cpu:g}% CPU."})
    disk = stats.get("disk_mb")
    if record.get("active") and disk is not None and disk < LOW_DISK_MB:
        out.append({"key": "disk", "text": f"Low disk space for the recording: {disk / 1024:.1f} GB left."})
    return out


def format_timecode(elapsed: timedelta) -> str:
    """``HH:MM:SS.mmm``, the shape of obs-websocket's ``outputTimecode``."""
    ms = max(0, int(elapsed.total_seconds() * 1000))
    secs, ms = divmod(ms, 1000)
    mins, secs = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}.{ms:03d}"
