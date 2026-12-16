"""OBS commands shared by the dashboard's REST endpoints and the Touch Portal plugin.

Every method checks the request against the connector's in-memory state first
so callers get a clear message ("OBS has no scene named X") rather than an OBS
error code, then sends one or two obs-websocket requests, each bounded by the
connector's request timeout.

Failures raise ``ObsCommandError`` with an HTTP-style status:

- 503: OBS isn't connected
- 404: no such scene, source or audio input
- 409: not possible right now (studio mode off, replay buffer not running)
- 502: OBS refused or didn't answer

Names are matched case-insensitively, and results report OBS's own spelling.
Start and stop are idempotent: starting a stream that's already live succeeds
with ``changed: false``, which suits tablet buttons that may be pressed twice.
"""

from __future__ import annotations

from typing import Any, Literal

from .connectors.obs import ObsConnector, ObsError

OutputAction = Literal["start", "stop", "toggle"]
SceneTarget = Literal["program", "preview"]


class ObsCommandError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class ObsCommands:
    def __init__(self, obs: ObsConnector) -> None:
        self.obs = obs

    # ----- helpers ----------------------------------------------------------

    def _need_connection(self) -> None:
        if not self.obs.is_connected:
            raise ObsCommandError(503, "OBS isn't connected")

    async def _send(self, request_type: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return await self.obs.request(request_type, data)
        except ObsError as exc:
            raise ObsCommandError(502, str(exc)) from None

    def _scene(self, name: str | None) -> str:
        if not name or not name.strip():
            if self.obs.current_scene is None:
                raise ObsCommandError(409, "OBS hasn't reported a current scene")
            return self.obs.current_scene
        found = self.obs.find_scene(name)
        if found is None:
            raise ObsCommandError(404, f'OBS has no scene named "{name}"')
        return found

    def _audio_input(self, name: str | None) -> str:
        if not name or not name.strip():
            mic = self.obs.mic_name
            if mic is None:
                raise ObsCommandError(404, "No microphone source found. Pick one in Settings, OBS.")
            name = mic
        found = self.obs.find_input(name)
        if found is None:
            raise ObsCommandError(404, f'OBS has no audio source named "{name}"')
        return found

    # ----- scenes and sources -----------------------------------------------

    async def set_scene(self, scene: str, target: SceneTarget = "program") -> dict[str, Any]:
        """Switch the program scene, or the preview scene in studio mode."""
        self._need_connection()
        if not scene or not scene.strip():
            raise ObsCommandError(422, "Name the scene to switch to")
        name = self._scene(scene)
        if target == "preview":
            if not self.obs.studio_mode:
                raise ObsCommandError(409, "Studio mode is off in OBS, so there's no preview scene")
            await self._send("SetCurrentPreviewScene", {"sceneName": name})
        else:
            await self._send("SetCurrentProgramScene", {"sceneName": name})
        return {"scene": name, "target": target}

    async def set_source_visible(
        self, source: str, scene: str | None = None, visible: bool | None = None
    ) -> dict[str, Any]:
        """Show, hide or (visible=None) toggle a source in a scene (default: the current program scene)."""
        self._need_connection()
        scene_name = self._scene(scene)
        wanted = source.strip().lower()
        items = self.obs.scene_items.get(scene_name, [])
        item = next((i for i in items if i["name"] == source), None) or next(
            (i for i in items if i["name"].lower() == wanted), None
        )
        if item is not None:
            item_id, name, enabled = item["id"], item["name"], bool(item["enabled"])
        else:
            # Not in our copy (e.g. inside a group): ask OBS, which matches exact names only.
            try:
                found = await self.obs.request("GetSceneItemId", {"sceneName": scene_name, "sourceName": source})
                item_id, name = found["sceneItemId"], source
                current = await self.obs.request(
                    "GetSceneItemEnabled", {"sceneName": scene_name, "sceneItemId": item_id}
                )
                enabled = bool(current.get("sceneItemEnabled"))
            except (ObsError, KeyError):
                raise ObsCommandError(404, f'The scene "{scene_name}" has no source named "{source}"') from None
        new = (not enabled) if visible is None else visible
        await self._send("SetSceneItemEnabled", {"sceneName": scene_name, "sceneItemId": item_id, "sceneItemEnabled": new})
        return {"scene": scene_name, "source": name, "visible": new}

    # ----- audio ------------------------------------------------------------

    async def set_mute(self, input_name: str | None = None, muted: bool | None = None) -> dict[str, Any]:
        """Mute, unmute or (muted=None) toggle an audio input. No input means the mic."""
        self._need_connection()
        name = self._audio_input(input_name)
        if muted is None:
            result = await self._send("ToggleInputMute", {"inputName": name})
            new = bool(result.get("inputMuted"))
        else:
            await self._send("SetInputMute", {"inputName": name, "inputMuted": muted})
            new = muted
        return {"input": name, "muted": new}

    async def set_volume(self, input_name: str | None, *, mul: float | None = None, db: float | None = None) -> dict[str, Any]:
        """Set an audio input's volume, as a multiplier (0..20, 1 = 0 dB) or in dB (-100..26). No input means the mic."""
        self._need_connection()
        name = self._audio_input(input_name)
        if (mul is None) == (db is None):
            raise ObsCommandError(422, "Give the volume as either mul or db")
        if mul is not None:
            mul = min(max(float(mul), 0.0), 20.0)
            await self._send("SetInputVolume", {"inputName": name, "inputVolumeMul": mul})
            return {"input": name, "volume_mul": mul}
        db = min(max(float(db), -100.0), 26.0)  # type: ignore[arg-type]
        await self._send("SetInputVolume", {"inputName": name, "inputVolumeDb": db})
        return {"input": name, "volume_db": db}

    # ----- outputs ----------------------------------------------------------

    async def _output(self, state: dict[str, Any], prefix: str, action: OutputAction) -> dict[str, Any]:
        self._need_connection()
        active = bool(state.get("active"))
        want = (not active) if action == "toggle" else action == "start"
        if want == active:
            return {"active": active, "changed": False}
        await self._send(f"{'Start' if want else 'Stop'}{prefix}")
        return {"active": want, "changed": True}

    async def stream(self, action: OutputAction = "toggle") -> dict[str, Any]:
        return await self._output(self.obs.stream, "Stream", action)

    async def record(self, action: OutputAction = "toggle") -> dict[str, Any]:
        return await self._output(self.obs.record, "Record", action)

    async def save_replay(self) -> dict[str, Any]:
        self._need_connection()
        if not self.obs.replay.get("available"):
            raise ObsCommandError(409, "The replay buffer is turned off in OBS (Settings, Output, Replay Buffer)")
        if not self.obs.replay.get("active"):
            raise ObsCommandError(409, "The replay buffer isn't running. Start it in OBS first.")
        await self._send("SaveReplayBuffer")
        return {"saved": True}

    # ----- studio mode ------------------------------------------------------

    async def studio_transition(self, scene: str | None = None) -> dict[str, Any]:
        """Transition preview to program, optionally picking the preview scene first."""
        self._need_connection()
        if not self.obs.studio_mode:
            raise ObsCommandError(409, "Studio mode is off in OBS")
        if scene and scene.strip():
            name = self._scene(scene)
            await self._send("SetCurrentPreviewScene", {"sceneName": name})
        else:
            name = self.obs.preview_scene
        await self._send("TriggerStudioModeTransition")
        return {"scene": name}
