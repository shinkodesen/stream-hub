"""Capture-anchored timestamps.

A segment's time is ``anchor + sample_offset / sample_rate``: it depends on
when the audio was captured, not on how long transcription took. The anchor
is the wall-clock time of sample 0. It's re-synced periodically from recent
(sample offset, wall time) observations, using their median so callback
jitter doesn't move it, which corrects slow drift between the sound card's
clock and the PC's clock. Losing samples (an overflow) resets it.
"""

from __future__ import annotations

import statistics
from collections import deque


class CaptureClock:
    def __init__(self, sample_rate: int = 16000, resync_seconds: float = 60.0, window: int = 64) -> None:
        self.sample_rate = sample_rate
        self.resync_samples = int(resync_seconds * sample_rate)
        self.anchor: float | None = None
        self._recent: deque[float] = deque(maxlen=window)
        self._last_sync_offset = 0

    def observe(self, offset: int, wall: float) -> None:
        """Record that sample ``offset`` was captured at wall-clock time ``wall`` (epoch seconds)."""
        estimate = wall - offset / self.sample_rate
        self._recent.append(estimate)
        if self.anchor is None:
            self.anchor = estimate
            self._last_sync_offset = offset
        elif offset - self._last_sync_offset >= self.resync_samples:
            self.anchor = statistics.median(self._recent)
            self._last_sync_offset = offset

    def reset(self) -> None:
        """Forget the anchor, e.g. after samples were lost; the next observation sets it."""
        self.anchor = None
        self._recent.clear()

    def wall_at(self, offset: int) -> float:
        if self.anchor is None:
            raise RuntimeError("No audio captured yet")
        return self.anchor + offset / self.sample_rate
