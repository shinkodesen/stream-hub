"""A small fake obs-websocket v5 server for tests. Never talks to a real OBS."""

from __future__ import annotations

import json
from typing import Any

from websockets.asyncio.server import ServerConnection

from stream_hub.connectors.streamerbot import auth_response

NOT_AUDIO = 604  # what OBS answers GetInputMute for a source without audio (InvalidInputKind-ish)


class FakeObs:
    def __init__(self, password: str | None = None) -> None:
        self.password = password
        self.identify: dict[str, Any] | None = None
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.clients: set[ServerConnection] = set()
        self.studio_mode = False
        self.program = "Starting"
        self.preview = "Starting"
        # sceneIndex 0 is the bottom of OBS's list.
        self.scenes: dict[str, list[dict[str, Any]]] = {
            "Ending": [],
            "Game": [
                {"sceneItemId": 1, "sourceName": "Game Capture", "sceneItemEnabled": True, "inputKind": "game_capture", "isGroup": None, "sceneItemIndex": 0},
                {"sceneItemId": 2, "sourceName": "Webcam", "sceneItemEnabled": True, "inputKind": "dshow_input", "isGroup": None, "sceneItemIndex": 1},
                {"sceneItemId": 3, "sourceName": "Alerts", "sceneItemEnabled": False, "inputKind": "browser_source", "isGroup": None, "sceneItemIndex": 2},
            ],
            "Starting": [
                {"sceneItemId": 1, "sourceName": "Countdown", "sceneItemEnabled": True, "inputKind": "text_gdiplus_v3", "isGroup": None, "sceneItemIndex": 0},
            ],
        }
        self.scene_order = ["Ending", "Game", "Starting"]  # bottom to top
        self.inputs: dict[str, dict[str, Any]] = {
            "Mic/Aux": {"kind": "wasapi_input_capture", "muted": False},
            "Desktop Audio": {"kind": "wasapi_output_capture", "muted": False},
            "Game Capture": {"kind": "game_capture", "muted": None},  # no audio
            "Webcam": {"kind": "dshow_input", "muted": None},
            "Alerts": {"kind": "browser_source", "muted": None},
            "Countdown": {"kind": "text_gdiplus_v3", "muted": None},
        }
        self.streaming = False
        self.recording = False
        self.replay_configured = True
        self.replay_active = True
        self.stats = {
            "cpuUsage": 12.5, "memoryUsage": 512.0, "availableDiskSpace": 100_000.0, "activeFps": 60.0,
            "averageFrameRenderTime": 2.1, "renderSkippedFrames": 0, "renderTotalFrames": 1000,
            "outputSkippedFrames": 0, "outputTotalFrames": 1000,
        }
        self.stream_frames = {"outputSkippedFrames": 0, "outputTotalFrames": 0}

    # ----- server -----------------------------------------------------------

    async def handler(self, ws: ServerConnection) -> None:
        hello: dict[str, Any] = {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1}
        if self.password:
            hello["authentication"] = {"challenge": "chal", "salt": "salty"}
        await ws.send(json.dumps({"op": 0, "d": hello}))
        msg = json.loads(await ws.recv())
        assert msg["op"] == 1
        self.identify = msg["d"]
        if self.password and msg["d"].get("authentication") != auth_response(self.password, "salty", "chal"):
            await ws.close(4009, "Authentication failed.")
            return
        await ws.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
        self.clients.add(ws)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("op") != 6:
                    continue
                d = msg["d"]
                rtype, data = d["requestType"], d.get("requestData") or {}
                self.requests.append((rtype, data))
                ok, response, code, comment, events = self.handle(rtype, data)
                reply: dict[str, Any] = {
                    "requestType": rtype,
                    "requestId": d["requestId"],
                    "requestStatus": {"result": ok, "code": 100 if ok else code, **({"comment": comment} if comment else {})},
                }
                if ok and response is not None:
                    reply["responseData"] = response
                await ws.send(json.dumps({"op": 7, "d": reply}))
                for etype, edata in events:
                    await self.emit(etype, edata)
        finally:
            self.clients.discard(ws)

    async def emit(self, event_type: str, data: dict[str, Any]) -> None:
        for ws in list(self.clients):
            await ws.send(json.dumps({"op": 5, "d": {"eventType": event_type, "eventIntent": 0, "eventData": data}}))

    async def drop_clients(self) -> None:
        for ws in list(self.clients):
            await ws.close()

    # ----- requests ---------------------------------------------------------

    def handle(self, rtype: str, data: dict[str, Any]) -> tuple[bool, dict[str, Any] | None, int, str | None, list[tuple[str, dict[str, Any]]]]:
        events: list[tuple[str, dict[str, Any]]] = []

        def ok(resp: dict[str, Any] | None = None) -> Any:
            return True, resp, 100, None, events

        def fail(code: int, comment: str) -> Any:
            return False, None, code, comment, []

        if rtype == "GetVersion":
            return ok({"obsVersion": "30.2.0", "obsWebSocketVersion": "5.5.0", "rpcVersion": 1})
        if rtype == "GetStudioModeEnabled":
            return ok({"studioModeEnabled": self.studio_mode})
        if rtype == "GetSceneList":
            return ok({
                "currentProgramSceneName": self.program,
                "currentPreviewSceneName": self.preview if self.studio_mode else None,
                "scenes": [{"sceneIndex": i, "sceneName": n, "sceneUuid": f"u-{n}"} for i, n in enumerate(self.scene_order)],
            })
        if rtype == "GetSceneItemList":
            if data["sceneName"] not in self.scenes:
                return fail(600, "No source was found by the name of `sceneName`.")
            return ok({"sceneItems": self.scenes[data["sceneName"]]})
        if rtype == "GetInputList":
            return ok({"inputs": [{"inputName": n, "inputKind": v["kind"], "unversionedInputKind": v["kind"]} for n, v in self.inputs.items()]})
        if rtype in ("GetInputMute", "SetInputMute", "ToggleInputMute"):
            inp = self.inputs.get(data["inputName"])
            if inp is None:
                return fail(600, "No source was found by the name of `inputName`.")
            if inp["muted"] is None:
                return fail(NOT_AUDIO, "The specified input does not support audio.")
            if rtype == "GetInputMute":
                return ok({"inputMuted": inp["muted"]})
            inp["muted"] = (not inp["muted"]) if rtype == "ToggleInputMute" else bool(data["inputMuted"])
            events.append(("InputMuteStateChanged", {"inputName": data["inputName"], "inputMuted": inp["muted"]}))
            return ok({"inputMuted": inp["muted"]} if rtype == "ToggleInputMute" else None)
        if rtype == "GetSpecialInputs":
            return ok({"desktop1": "Desktop Audio", "desktop2": None, "mic1": "Mic/Aux", "mic2": None, "mic3": None, "mic4": None})
        if rtype == "GetStreamStatus":
            return ok({"outputActive": self.streaming, "outputReconnecting": False, "outputTimecode": "00:01:00.000", **self.stream_frames})
        if rtype == "GetRecordStatus":
            return ok({"outputActive": self.recording, "outputPaused": False, "outputTimecode": "00:00:30.000"})
        if rtype == "GetReplayBufferStatus":
            if not self.replay_configured:
                return fail(604, "Replay buffer is not available.")
            return ok({"outputActive": self.replay_active})
        if rtype == "GetStats":
            return ok(dict(self.stats))
        if rtype in ("SetCurrentProgramScene", "SetCurrentPreviewScene"):
            name = data["sceneName"]
            if name not in self.scenes:
                return fail(600, "No source was found by the name of `sceneName`.")
            if rtype == "SetCurrentProgramScene":
                self.program = name
                events.append(("CurrentProgramSceneChanged", {"sceneName": name, "sceneUuid": f"u-{name}"}))
            else:
                if not self.studio_mode:
                    return fail(506, "Studio mode is not active.")
                self.preview = name
                events.append(("CurrentPreviewSceneChanged", {"sceneName": name, "sceneUuid": f"u-{name}"}))
            return ok()
        if rtype == "GetSceneItemId":
            item = next((i for i in self.scenes.get(data["sceneName"], []) if i["sourceName"] == data["sourceName"]), None)
            if item is None:
                return fail(600, "No scene items were found in the specified scene by that name.")
            return ok({"sceneItemId": item["sceneItemId"]})
        if rtype == "GetSceneItemEnabled":
            item = next((i for i in self.scenes.get(data["sceneName"], []) if i["sceneItemId"] == data["sceneItemId"]), None)
            if item is None:
                return fail(600, "No scene item found.")
            return ok({"sceneItemEnabled": item["sceneItemEnabled"]})
        if rtype == "SetSceneItemEnabled":
            item = next((i for i in self.scenes.get(data["sceneName"], []) if i["sceneItemId"] == data["sceneItemId"]), None)
            if item is None:
                return fail(600, "No scene item found.")
            item["sceneItemEnabled"] = bool(data["sceneItemEnabled"])
            events.append(("SceneItemEnableStateChanged", {"sceneName": data["sceneName"], "sceneItemId": item["sceneItemId"], "sceneItemEnabled": item["sceneItemEnabled"]}))
            return ok()
        if rtype in ("StartStream", "StopStream", "ToggleStream"):
            want = {"StartStream": True, "StopStream": False}.get(rtype, not self.streaming)
            if want == self.streaming:
                return fail(500 if want else 501, "The stream output is already running." if want else "The stream output is not running.")
            self.streaming = want
            events.append(("StreamStateChanged", {"outputActive": want, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED" if want else "OBS_WEBSOCKET_OUTPUT_STOPPED"}))
            return ok({"outputActive": want} if rtype == "ToggleStream" else None)
        if rtype in ("StartRecord", "StopRecord", "ToggleRecord"):
            want = {"StartRecord": True, "StopRecord": False}.get(rtype, not self.recording)
            if want == self.recording:
                return fail(500 if want else 501, "The record output is already running." if want else "The record output is not running.")
            self.recording = want
            events.append(("RecordStateChanged", {"outputActive": want, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED" if want else "OBS_WEBSOCKET_OUTPUT_STOPPED", "outputPath": None}))
            return ok()
        if rtype == "SaveReplayBuffer":
            if not self.replay_active:
                return fail(501, "Replay buffer is not active.")
            events.append(("ReplayBufferSaved", {"savedReplayPath": "C:/Videos/Replay 2026-12-06.mkv"}))
            return ok()
        if rtype == "TriggerStudioModeTransition":
            if not self.studio_mode:
                return fail(506, "Studio mode is not active.")
            self.program, self.preview = self.preview, self.program
            events.append(("CurrentProgramSceneChanged", {"sceneName": self.program}))
            return ok()
        return fail(204, f"Unknown request type {rtype}")
