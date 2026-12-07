"""Split a live audio stream into phrases with a speech detector (Silero VAD).

The segmenter keeps a rolling buffer and, every half second, asks the
detector for speech regions in it. A detector returns ``(start, end)`` sample
ranges, already merged across pauses shorter than the minimum silence, so
every region except the last is finished; the last one is finished once the
buffer holds enough silence after it. Finished regions are cut out (with a
little padding) as phrases, and the buffer is trimmed. A region that grows
past the maximum length is cut there.

Imported only in the worker process (needs numpy).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .protocol import SAMPLE_RATE

# Returns speech regions as (start, end) sample indexes into the given audio.
Detector = Callable[[np.ndarray], list[tuple[int, int]]]


@dataclass
class Phrase:
    audio: np.ndarray
    start: int  # absolute sample offset of audio[0]
    end: int  # absolute sample offset just past the last sample


class PhraseSegmenter:
    def __init__(
        self,
        detector: Detector,
        *,
        sample_rate: int = SAMPLE_RATE,
        min_silence_ms: int = 500,
        max_segment_seconds: float = 30.0,
        pad_ms: int = 200,
        check_every_ms: int = 500,
    ) -> None:
        self.detector = detector
        self.sr = sample_rate
        self.min_silence = sample_rate * min_silence_ms // 1000
        self.max_len = int(sample_rate * max_segment_seconds)
        self.pad = sample_rate * pad_ms // 1000
        self.check_every = sample_rate * check_every_ms // 1000
        self._buf = np.zeros(0, dtype=np.float32)
        self._start = 0  # absolute offset of _buf[0]
        self._since_check = 0

    @property
    def buffered_end(self) -> int:
        return self._start + len(self._buf)

    def feed(self, samples: np.ndarray, offset: int) -> list[Phrase]:
        """Add captured samples starting at absolute ``offset``. Returns finished phrases."""
        phrases: list[Phrase] = []
        if len(self._buf) and offset != self.buffered_end:
            # Samples were lost: finish what we have rather than splice across the gap.
            phrases += self._detect(final=True)
        if not len(self._buf):
            self._start = offset
        self._buf = np.concatenate([self._buf, samples.astype(np.float32, copy=False)])
        self._since_check += len(samples)
        if self._since_check >= self.check_every:
            self._since_check = 0
            phrases += self._detect(final=False)
        return phrases

    def flush(self) -> list[Phrase]:
        """Finish any speech in the buffer (e.g. when audio stops)."""
        return self._detect(final=True)

    def _cut(self, start: int, end: int) -> Phrase:
        return Phrase(self._buf[start:end].copy(), self._start + start, self._start + end)

    def _drop(self, upto: int) -> None:
        upto = max(0, min(upto, len(self._buf)))
        self._buf = self._buf[upto:]
        self._start += upto

    def _detect(self, final: bool) -> list[Phrase]:
        n = len(self._buf)
        if n == 0:
            return []
        regions = [(max(0, s), min(n, e)) for s, e in self.detector(self._buf) if e > s]
        phrases: list[Phrase] = []
        keep_from = max(0, n - self.pad)  # nothing pending: keep a little pre-roll
        for i, (start, end) in enumerate(regions):
            last = i == len(regions) - 1
            finished = final or not last or end <= n - self.min_silence
            too_long = end - start >= self.max_len
            if finished or too_long:
                lo = max(0, start - self.pad)
                if i > 0:
                    lo = max(lo, regions[i - 1][1])
                hi = min(n, end + self.pad)
                if not last:
                    hi = min(hi, regions[i + 1][0])
                if too_long and not finished:
                    hi = end  # cut mid-speech; the rest continues as a new phrase
                phrases.append(self._cut(lo, hi))
                keep_from = hi
            else:
                keep_from = max(0, start - self.pad)
                if i > 0:
                    keep_from = max(keep_from, regions[i - 1][1])
                break
        if final:
            keep_from = n
        self._drop(keep_from)
        return phrases


class EnergyDetector:
    """Loudness-based speech detector, used by the fake worker and tests."""

    def __init__(self, threshold: float = 0.02, min_silence_ms: int = 500, window: int = 512,
                 sample_rate: int = SAMPLE_RATE) -> None:
        self.threshold = threshold
        self.window = window
        self.min_silence = sample_rate * min_silence_ms // 1000

    def __call__(self, audio: np.ndarray) -> list[tuple[int, int]]:
        regions: list[tuple[int, int]] = []
        for i in range(0, len(audio), self.window):
            chunk = audio[i : i + self.window]
            if len(chunk) and float(np.sqrt(np.mean(chunk.astype(np.float64) ** 2))) >= self.threshold:
                end = i + len(chunk)
                if regions and i - regions[-1][1] < self.min_silence:
                    regions[-1] = (regions[-1][0], end)
                else:
                    regions.append((i, end))
        return regions


class SileroDetector:
    """Silero VAD, as bundled with faster-whisper."""

    def __init__(self, threshold: float = 0.5, min_silence_ms: int = 500, max_segment_seconds: float = 30.0) -> None:
        from faster_whisper.vad import VadOptions, get_speech_timestamps, get_vad_model

        get_vad_model()  # load it now rather than on the first phrase
        self._get = get_speech_timestamps
        self._options = VadOptions(
            threshold=threshold,
            min_silence_duration_ms=min_silence_ms,
            max_speech_duration_s=max_segment_seconds,
            min_speech_duration_ms=250,
            speech_pad_ms=0,  # the segmenter pads
        )

    def __call__(self, audio: np.ndarray) -> list[tuple[int, int]]:
        return [(int(r["start"]), int(r["end"])) for r in self._get(audio, self._options)]
