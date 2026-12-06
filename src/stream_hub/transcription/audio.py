"""Microphone capture with sounddevice, delivered as 16 kHz mono blocks.

Each block carries the absolute sample offset (at 16 kHz) of its first
sample. Offsets keep counting through lost audio, so timestamps stay right
and the segmenter sees the gap. The capture clock is fed from PortAudio's
ADC time for each callback (see clock.py).

If the device can't capture at 16 kHz directly (WASAPI usually can't), it's
opened at its own rate and resampled here.

Imported only in the worker process.
"""

from __future__ import annotations

import logging
import queue
import time
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from .clock import CaptureClock
from .protocol import SAMPLE_RATE, SetupProblem

log = logging.getLogger(__name__)

MAX_QUEUED_SECONDS = 120  # audio buffered while the model is busy before dropping


@dataclass
class AudioBlock:
    samples: np.ndarray  # float32, 16 kHz mono
    offset: int  # absolute sample offset of samples[0]


class AudioSource(Protocol):
    clock: CaptureClock
    name: str

    def start(self) -> None: ...
    def read(self, timeout: float) -> AudioBlock | None: ...
    def stop(self) -> None: ...


class Resampler:
    """Streaming linear resampler, with a box filter against aliasing when downsampling."""

    def __init__(self, src_rate: float, dst_rate: int = SAMPLE_RATE) -> None:
        self.step = src_rate / dst_rate
        self.box = max(1, round(self.step)) if self.step > 1 else 1
        self._tail = np.zeros(0, dtype=np.float32)  # unconsumed input (with filter history)
        self._pos = 0.0  # position of the next output sample within _tail

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.step == 1:
            return x.astype(np.float32, copy=False)
        data = np.concatenate([self._tail, x.astype(np.float32, copy=False)])
        if self.box > 1:
            kernel = np.ones(self.box, dtype=np.float32) / self.box
            filtered = np.convolve(data, kernel, mode="same")
        else:
            filtered = data
        n = len(data)
        # Leave a few samples at the end so the filter has context next time.
        usable = n - self.box - 1
        if usable <= self._pos:
            self._tail = data
            return np.zeros(0, dtype=np.float32)
        positions = np.arange(self._pos, usable, self.step)
        out = np.interp(positions, np.arange(n), filtered).astype(np.float32)
        next_pos = positions[-1] + self.step
        drop = int(next_pos) - self.box
        drop = max(0, drop)
        self._tail = data[drop:]
        self._pos = next_pos - drop
        return out


def device_id(name: str, hostapi: str) -> str:
    """How a device is named in settings: stable across restarts, unlike its index."""
    return f"{name} ({hostapi})"


def list_input_devices() -> list[dict[str, Any]]:
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    try:
        default_in = sd.default.device[0]
    except Exception:  # noqa: BLE001 - no default device
        default_in = -1
    out = []
    for index, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] <= 0:
            continue
        api = hostapis[dev["hostapi"]]["name"]
        out.append(
            {
                "id": device_id(dev["name"], api),
                "name": dev["name"],
                "hostapi": api,
                "channels": dev["max_input_channels"],
                "samplerate": dev["default_samplerate"],
                "default": index == default_in,
            }
        )
    return out


def _find_device(wanted: str) -> int | None:
    import sounddevice as sd

    if not wanted:
        return None
    hostapis = sd.query_hostapis()
    by_name = None
    for index, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] <= 0:
            continue
        if device_id(dev["name"], hostapis[dev["hostapi"]]["name"]) == wanted:
            return index
        if by_name is None and wanted.startswith(f"{dev['name']} ("):
            by_name = index
    if by_name is not None:
        return by_name
    raise LookupError(f"Microphone “{wanted}” wasn't found. Is it plugged in? You can pick another in Settings, Transcription.")


class SoundDeviceSource:
    def __init__(self, device: str = "", resync_seconds: float = 60.0) -> None:
        self.wanted = device
        self.clock = CaptureClock(SAMPLE_RATE, resync_seconds=resync_seconds)
        self.name = device or "Default input"
        self._queue: queue.Queue[tuple[np.ndarray, float, bool]] = queue.Queue()
        self._stream: Any = None
        self._resampler: Resampler | None = None
        self._offset = 0
        self._dropped = 0  # input samples dropped because the queue was full
        self._max_queued = 0
        self._rate = SAMPLE_RATE

    def start(self) -> None:
        import sounddevice as sd

        try:
            index = _find_device(self.wanted)
        except LookupError:
            raise
        except Exception as exc:  # noqa: BLE001 - PortAudio couldn't list devices
            raise SetupProblem(f"Couldn't list audio devices: {exc}") from exc
        info = sd.query_devices(index, "input")
        self.name = info["name"]
        hostapi = sd.query_hostapis(info["hostapi"])["name"]

        # Try 16 kHz directly (with WASAPI's converter), then the device's own rate.
        attempts: list[tuple[float, Any]] = []
        extra = sd.WasapiSettings(auto_convert=True) if "WASAPI" in hostapi else None
        attempts.append((SAMPLE_RATE, extra))
        native = float(info["default_samplerate"])
        if native != SAMPLE_RATE:
            attempts.append((native, None))
        last_error: Exception | None = None
        for rate, settings in attempts:
            try:
                self._stream = sd.InputStream(
                    device=index, channels=1, samplerate=rate, dtype="float32",
                    blocksize=int(rate // 10), callback=self._callback, extra_settings=settings,
                )
            except Exception as exc:  # noqa: BLE001 - try the next rate
                last_error = exc
                continue
            self._rate = int(rate)
            break
        if self._stream is None:
            raise RuntimeError(f"Couldn't open “{self.name}”: {last_error}")
        self._resampler = Resampler(self._rate) if self._rate != SAMPLE_RATE else None
        self._max_queued = MAX_QUEUED_SECONDS * 10
        self._stream.start()
        log.info("Capturing from %s (%s) at %d Hz", self.name, hostapi, self._rate)

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        now = time.time()
        try:
            latency = float(time_info.currentTime) - float(time_info.inputBufferAdcTime)
        except Exception:  # noqa: BLE001
            latency = 0.0
        if not (0.0 <= latency < 2.0):
            latency = frames / self._rate
        lost = bool(status and status.input_overflow)
        if self._queue.qsize() >= self._max_queued:
            self._dropped += frames
            return
        self._queue.put_nowait((indata[:, 0].copy(), now - latency, lost))

    def read(self, timeout: float) -> AudioBlock | None:
        try:
            raw, wall, lost = self._queue.get(timeout=timeout)
        except queue.Empty:
            return None
        if self._dropped:
            dropped, self._dropped = self._dropped, 0
            self._offset += int(dropped * SAMPLE_RATE / self._rate)
            log.warning("Transcriber fell behind; skipped %.1f s of audio", dropped / self._rate)
            lost = True
        if lost:
            self.clock.reset()
        samples = self._resampler.process(raw) if self._resampler else raw
        self.clock.observe(self._offset, wall)
        block = AudioBlock(samples, self._offset)
        self._offset += len(samples)
        return block

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.abort()
                self._stream.close()
            except Exception:  # noqa: BLE001
                log.debug("Closing the audio stream failed", exc_info=True)
            self._stream = None
