"""Dashboard WebSocket: a `hello` snapshot, then every bus message as it happens.

Message envelope: {"type": "hello" | "event" | "status" | "live_state" | "settings.changed", "data": ...}
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..access import TOKEN_COOKIE, host_header_allowed, is_loopback, origin_allowed, token_valid

if TYPE_CHECKING:
    from ..app import Hub

log = logging.getLogger(__name__)
router = APIRouter()


def _authorized(websocket: WebSocket, hub: Hub) -> bool:
    if not host_header_allowed(websocket.headers.get("host"), hub.lan_active):
        return False
    if not origin_allowed(websocket.headers.get("origin"), hub.lan_active):
        return False
    if is_loopback(websocket.client.host if websocket.client else None):
        return True
    if not hub.lan_active:
        return False
    token = websocket.query_params.get("token") or websocket.cookies.get(TOKEN_COOKIE)
    return token_valid(token, hub.lan_token)


@router.websocket("/ws")
async def dashboard_ws(websocket: WebSocket) -> None:
    hub: Hub = websocket.app.state.hub
    if not _authorized(websocket, hub):
        await websocket.close(code=4401)
        return
    await websocket.accept()

    # Subscribe before taking the snapshot so nothing is missed in between;
    # the client drops duplicate event ids.
    with hub.bus.subscribe() as queue:
        await websocket.send_json({"type": "hello", "data": await hub.snapshot()})

        async def pump() -> None:
            while True:
                await websocket.send_json(await queue.get())

        async def drain() -> None:
            # The client doesn't send commands yet; reading detects disconnects.
            while True:
                await websocket.receive_text()

        tasks = [asyncio.create_task(pump()), asyncio.create_task(drain())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    log.debug("WebSocket closed: %r", exc)
        finally:
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
