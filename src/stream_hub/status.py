"""Connector health registry, broadcast to the dashboard as `status` notices."""

from __future__ import annotations

from .bus import EventBus
from .models import ConnectorState, ConnectorStatus, utcnow

# (name, label, phase that builds it)
PLANNED_CONNECTORS: list[tuple[str, str, int]] = [
    ("twitch", "Twitch", 2),
    ("streamerbot", "Streamer.bot", 2),
    ("transcription", "Transcription", 3),
    ("obs", "OBS", 4),
    ("touchportal", "Touch Portal", 5),
    ("youtube", "YouTube", 6),
]


class StatusRegistry:
    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._statuses: dict[str, ConnectorStatus] = {
            name: ConnectorStatus(
                name=name,
                label=label,
                state=ConnectorState.UNAVAILABLE,
                detail=f"Arrives in Phase {phase}",
            )
            for name, label, phase in PLANNED_CONNECTORS
        }

    def snapshot(self) -> list[dict[str, object]]:
        return [s.model_dump(mode="json") for s in self._statuses.values()]

    async def set(self, name: str, state: ConnectorState, detail: str | None = None) -> None:
        current = self._statuses.get(name)
        label = current.label if current else name
        status = ConnectorStatus(name=name, label=label, state=state, detail=detail, updated_at=utcnow())
        self._statuses[name] = status
        await self.bus.notify("status", status.model_dump(mode="json"))
