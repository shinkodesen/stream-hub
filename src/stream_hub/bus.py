"""In-process event bus.

- ``publish(event)``: runs processors (which may enrich the event, e.g. set its
  session id), then event handlers (e.g. the database logger), then pushes the
  event to every WebSocket subscriber queue. Duplicate event ids are dropped.
- ``notify(type, data)``: non-event notices (connector status, live state,
  settings changes) for notice handlers and subscribers.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

from .models import HubEvent

log = logging.getLogger(__name__)

EventFn = Callable[[HubEvent], Awaitable[None]]
NoticeFn = Callable[[dict[str, Any]], Awaitable[None]]


class EventBus:
    def __init__(self, dedupe_size: int = 5000) -> None:
        self._processors: list[EventFn] = []
        self._handlers: list[EventFn] = []
        self._notice_handlers: dict[str, list[NoticeFn]] = defaultdict(list)
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedupe_size = dedupe_size

    def add_processor(self, fn: EventFn) -> None:
        self._processors.append(fn)

    def on_event(self, fn: EventFn) -> None:
        self._handlers.append(fn)

    def on_notice(self, notice_type: str, fn: NoticeFn) -> None:
        self._notice_handlers[notice_type].append(fn)

    async def publish(self, event: HubEvent) -> bool:
        """Publish an event. Returns False if it was a duplicate."""
        if event.id in self._seen:
            return False
        self._seen[event.id] = None
        if len(self._seen) > self._dedupe_size:
            self._seen.popitem(last=False)

        for fn in (*self._processors, *self._handlers):
            try:
                await fn(event)
            except Exception:
                log.exception("Event handler %r failed for %s", fn, event.kind)

        self._broadcast({"type": "event", "data": event.model_dump(mode="json")})
        return True

    async def notify(self, notice_type: str, data: dict[str, Any]) -> None:
        for fn in list(self._notice_handlers.get(notice_type, ())):
            try:
                await fn(data)
            except Exception:
                log.exception("Notice handler %r failed for %s", fn, notice_type)
        self._broadcast({"type": notice_type, "data": data})

    @contextmanager
    def subscribe(self, maxsize: int = 1000) -> Iterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self._queues.add(queue)
        try:
            yield queue
        finally:
            self._queues.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._queues)

    def _broadcast(self, message: dict[str, Any]) -> None:
        for queue in list(self._queues):
            if queue.full():
                # Slow consumer: drop its oldest message rather than block everyone.
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(message)
