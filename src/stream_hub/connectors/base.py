"""Shared connector lifecycle: a supervised run loop with backoff and status reporting.

Subclasses implement:
- ``configured()``: return None if ready to connect, else a reason shown as the
  "disabled" status detail (e.g. "Not connected to Twitch").
- ``run()``: connect and process until the connection ends. Call
  ``await self.connected(detail)`` once established; returning or raising
  reconnects after a backoff (reset by a successful connection).

Connectors restart when a settings section they watch changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from ..bus import EventBus
from ..models import ConnectorState
from ..status import StatusRegistry

log = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 60.0


class AuthError(Exception):
    """Credentials are missing or rejected; retrying won't help until the user acts."""


class Connector:
    name: str = "connector"
    watches: tuple[str, ...] = ()  # settings sections that trigger a restart

    def __init__(self, bus: EventBus, status: StatusRegistry) -> None:
        self.bus = bus
        self.status = status
        self._task: asyncio.Task[None] | None = None
        self._backoff = 1.0
        self._restarting: asyncio.Task[None] | None = None
        self.log = logging.getLogger(f"stream_hub.connectors.{self.name}")
        if self.watches:
            bus.on_notice("settings.changed", self._on_settings_changed)

    # ----- to implement -----------------------------------------------------

    def configured(self) -> str | None:
        return None

    async def run(self) -> None:
        raise NotImplementedError

    # ----- lifecycle --------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._task = asyncio.create_task(self._supervise(), name=f"connector-{self.name}")

    async def stop(self) -> None:
        if self._restarting is not None and self._restarting is not asyncio.current_task():
            self._restarting.cancel()
            self._restarting = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def restart(self) -> None:
        await self.stop()
        self._backoff = 1.0
        await self.start()

    def request_restart(self) -> None:
        """Restart from a separate task. Safe to call from code the connector's own
        task is running (awaiting restart() there would wait on itself)."""
        if self._restarting is None or self._restarting.done():
            self._restarting = asyncio.create_task(self.restart(), name=f"connector-{self.name}-restart")

    async def connected(self, detail: str | None = None) -> None:
        self._backoff = 1.0
        await self.status.set(self.name, ConnectorState.CONNECTED, detail)

    async def _supervise(self) -> None:
        while True:
            reason = self.configured()
            if reason is not None:
                await self.status.set(self.name, ConnectorState.DISABLED, reason)
                return  # restarted by a settings change or an explicit restart()
            await self.status.set(self.name, ConnectorState.CONNECTING)
            try:
                await self.run()
                detail = "Connection closed"
            except asyncio.CancelledError:
                raise
            except AuthError as exc:
                self.log.warning("%s needs attention: %s", self.name, exc)
                await self.status.set(self.name, ConnectorState.ERROR, str(exc))
                return
            except Exception as exc:  # noqa: BLE001 - any failure means reconnect
                self.log.warning("%s disconnected: %s", self.name, exc, exc_info=self.log.isEnabledFor(logging.DEBUG))
                detail = str(exc) or exc.__class__.__name__
            end = "" if detail.endswith((".", "?", "!")) else "."
            await self.status.set(
                self.name, ConnectorState.DISCONNECTED, f"{detail}{end} Retrying in {int(self._backoff)}s"
            )
            await asyncio.sleep(self._backoff)
            self._backoff = min(self._backoff * 2, MAX_BACKOFF_SECONDS)

    async def _on_settings_changed(self, data: dict[str, Any]) -> None:
        if data.get("section") in self.watches:
            self.log.info("Settings changed; restarting %s", self.name)
            self.request_restart()
