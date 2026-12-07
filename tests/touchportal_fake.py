"""A small fake Touch Portal plugin server (newline-delimited JSON over TCP). Never talks to the real one."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from stream_hub.touchportal.entry import ENTRY_VERSION


class FakeTouchPortal:
    def __init__(self, sdk_version: int = 10, plugin_version: int = ENTRY_VERSION, answer_pair: bool = True) -> None:
        self.sdk_version = sdk_version
        self.plugin_version = plugin_version
        self.answer_pair = answer_pair
        self.received: list[dict[str, Any]] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.connections = 0
        self.server: asyncio.Server | None = None

    async def start(self, port: int = 0) -> int:
        self.server = await asyncio.start_server(self.handler, "127.0.0.1", port)
        return int(self.server.sockets[0].getsockname()[1])

    async def close(self) -> None:
        if self.server is None:
            return
        self.server.close()
        await self.drop_clients()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.server.wait_closed(), timeout=2)
        self.server = None

    async def drop_clients(self) -> None:
        for w in list(self.writers):
            w.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(w.wait_closed(), timeout=1)
        self.writers.clear()

    async def handler(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.append(writer)
        try:
            while line := await reader.readline():
                assert line.endswith(b"\n")
                msg = json.loads(line)
                self.received.append(msg)
                if msg.get("type") == "pair" and self.answer_pair:
                    await self.send({
                        "type": "info",
                        "sdkVersion": self.sdk_version,
                        "tpVersionString": "4.4.0",
                        "tpVersionCode": 404000,
                        "pluginVersion": self.plugin_version,
                        "settings": [{"Stream Hub status": "Waiting for Stream Hub to connect"}],
                    })
        except (ConnectionError, OSError):
            pass
        finally:
            if writer in self.writers:
                self.writers.remove(writer)
            writer.close()

    async def send(self, msg: dict[str, Any]) -> None:
        for w in list(self.writers):
            w.write((json.dumps(msg) + "\n").encode())
            await w.drain()

    async def action(self, action_id: str, data: dict[str, Any] | None = None, kind: str = "action") -> None:
        await self.send({
            "type": kind,
            "pluginId": "stream_hub",
            "actionId": action_id,
            "data": [{"id": k, "value": v} for k, v in (data or {}).items()],
        })

    # ----- what the hub sent ------------------------------------------------

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.received if m.get("type") == kind]

    def states(self) -> dict[str, str]:
        return {m["id"]: m["value"] for m in self.of_type("stateUpdate")}

    def choices(self) -> dict[str, list[str]]:
        return {m["id"]: m["value"] for m in self.of_type("choiceUpdate") if "instanceId" not in m}

    def triggers(self, event_id: str | None = None) -> list[dict[str, Any]]:
        return [m for m in self.of_type("triggerEvent") if event_id is None or m["eventId"] == event_id]
