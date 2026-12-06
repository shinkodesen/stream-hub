import asyncio

from stream_hub.bus import EventBus
from stream_hub.connectors import AuthError, Connector
from stream_hub.status import StatusRegistry


class Flaky(Connector):
    name = "flaky"
    watches = ("platforms",)

    def __init__(self, bus: EventBus, status: StatusRegistry) -> None:
        super().__init__(bus, status)
        self.runs = 0
        self.reason: str | None = None
        self.fail_with: Exception | None = None

    def configured(self) -> str | None:
        return self.reason

    async def run(self) -> None:
        self.runs += 1
        if self.fail_with:
            raise self.fail_with
        await self.connected("ok")
        await asyncio.sleep(3600)


def state(status: StatusRegistry, name: str = "flaky") -> str:
    return next(s["state"] for s in status.snapshot() if s["name"] == name)


async def test_connects_and_stops():
    bus = EventBus()
    status = StatusRegistry(bus)
    c = Flaky(bus, status)
    await c.start()
    await asyncio.sleep(0.01)
    assert state(status) == "connected" and c.runs == 1
    await c.stop()
    assert not c.running


async def test_not_configured_reports_disabled():
    bus = EventBus()
    status = StatusRegistry(bus)
    c = Flaky(bus, status)
    c.reason = "Not connected"
    await c.start()
    await asyncio.sleep(0.01)
    assert state(status) == "disabled" and c.runs == 0


async def test_auth_error_stops_until_restart():
    bus = EventBus()
    status = StatusRegistry(bus)
    c = Flaky(bus, status)
    c.fail_with = AuthError("Reconnect Twitch")
    await c.start()
    await asyncio.sleep(0.01)
    assert state(status) == "error" and not c.running

    c.fail_with = None
    await bus.notify("settings.changed", {"section": "platforms", "changed": [], "values": {}})
    await asyncio.sleep(0.01)
    assert state(status) == "connected"
    await c.stop()


async def test_other_errors_retry_with_backoff():
    bus = EventBus()
    status = StatusRegistry(bus)
    c = Flaky(bus, status)
    c.fail_with = ConnectionError("refused")
    await c.start()
    await asyncio.sleep(0.01)
    assert state(status) == "disconnected" and c.running
    detail = next(s["detail"] for s in status.snapshot() if s["name"] == "flaky")
    assert "refused" in detail and "Retrying" in detail
    await c.stop()
