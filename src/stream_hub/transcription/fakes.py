"""Fake audio and engine for tests and for running the worker without hardware.

``WorkerConfig.fake`` selects these in the worker process:

    {"phrases": ["hello", "world"],   # what the fake engine "hears", in order
     "speech_seconds": 1.0,            # tone length per phrase
     "silence_seconds": 1.0,           # silence after each phrase
     "speed": 20.0,                    # how much faster than real time to deliver audio
     "anchor": 1765047728.0,           # wall-clock time of sample 0 (epoch seconds)
     "scores": [[-0.2, 0.01], ...],    # optional (avg_logprob, no_speech_prob) per phrase
     "crash_after": 1}                 # optional: exit abruptly after this many phrases
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from .clock import CaptureClock
from .engine import EngineSegment, EngineWord
from .protocol import SAMPLE_RATE

BLOCK = SAMPLE_RATE // 10


class FakeAudioSource:
    """Tone bursts (speech) separated by silence, then silence forever."""

    def __init__(self, phrases: int, speech_seconds: float = 1.0, silence_seconds: float = 1.0,
                 speed: float = 20.0, anchor: float | None = None, lead_seconds: float = 0.5) -> None:
        self.name = "Fake microphone"
        self.clock = CaptureClock(SAMPLE_RATE)
        self.speed = speed
        self.anchor = time.time() if anchor is None else anchor
        t = np.arange(int(speech_seconds * SAMPLE_RATE)) / SAMPLE_RATE
        tone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        silence = np.zeros(int(silence_seconds * SAMPLE_RATE), dtype=np.float32)
        parts = [np.zeros(int(lead_seconds * SAMPLE_RATE), dtype=np.float32)]
        for _ in range(phrases):
            parts += [tone, silence]
        self._audio = np.concatenate(parts)
        self._offset = 0
        self._started = 0.0

    def start(self) -> None:
        self._started = time.monotonic()

    def read(self, timeout: float) -> Any:
        from .audio import AudioBlock

        due = self._started + (self._offset + BLOCK) / SAMPLE_RATE / self.speed
        wait = due - time.monotonic()
        if wait > timeout:
            time.sleep(timeout)
            return None
        if wait > 0:
            time.sleep(wait)
        chunk = self._audio[self._offset : self._offset + BLOCK]
        if len(chunk) < BLOCK:
            chunk = np.concatenate([chunk, np.zeros(BLOCK - len(chunk), dtype=np.float32)])
        block = AudioBlock(chunk, self._offset)
        self.clock.observe(self._offset, self.anchor + self._offset / SAMPLE_RATE)
        self._offset += BLOCK
        return block

    def stop(self) -> None:
        pass


class FakeEngine:
    """Returns the scripted phrases in order, one segment each, spanning the audio it's given."""

    def __init__(self, phrases: list[str], scores: list[list[float]] | None = None,
                 model: str = "fake", device: str = "cpu", compute_type: str = "int8") -> None:
        self.phrases = list(phrases)
        self.scores = scores or []
        self.model, self.device, self.compute_type = model, device, compute_type
        self.calls: list[tuple[int, str | None]] = []

    def transcribe(self, audio: Any, prompt: str | None = None) -> list[EngineSegment]:
        i = len(self.calls)
        self.calls.append((len(audio), prompt))
        if i >= len(self.phrases):
            return []
        text = self.phrases[i]
        logprob, no_speech = (self.scores[i] if i < len(self.scores) else (-0.2, 0.01))
        dur = len(audio) / SAMPLE_RATE
        words = text.split()
        step = dur / max(1, len(words))
        return [
            EngineSegment(
                start=0.0, end=dur, text=text, avg_logprob=logprob, no_speech_prob=no_speech,
                words=[EngineWord(f" {w}", k * step, (k + 1) * step, 0.9) for k, w in enumerate(words)],
            )
        ]

    def warm_up(self) -> None:
        pass
