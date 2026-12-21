"""The "transcription" connector: supervises the worker process and publishes
its segments as ``transcript`` events.

- Starts the worker when transcription is enabled, restarts it with backoff
  if it crashes, and stops it (bounded) when turned off or on shutdown.
- Segments with a high no-speech probability or a low average log
  probability are published with ``hidden: true``.
- While a phrase is being transcribed it sends a ``transcription`` notice
  (``{"processing": true, "since"}``), so the feed can show "Transcribing…".
- If the worker dies while first running the model on the GPU, the next
  start uses the CPU, so a broken CUDA install doesn't crash-loop.
- With "Only while live" on, the worker runs only while a stream is live:
  it starts when the first platform goes live and stops when the last one
  goes offline, freeing the GPU between streams.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from ..bus import EventBus
from ..connectors.base import AuthError, Connector
from ..models import ConnectorState, EventKind, HubEvent, Platform, parse_iso
from ..settings import SettingsService
from ..status import StatusRegistry
from . import INSTALL_COMMAND, extra_installed
from .bridge import ProcessWorker, WorkerHandle
from .protocol import WorkerConfig

log = logging.getLogger(__name__)

# Settings that need the worker restarted; the rest apply live.
LIGHT_MAX_SEGMENT_SECONDS = 15

WORKER_FIELDS = frozenset(
    {
        "enabled", "input_device", "model", "device", "language", "beam_size", "vad_threshold",
        "min_silence_ms", "max_segment_seconds", "condition_on_previous_text", "only_while_live", "light_gpu",
    }
)


class SetupError(AuthError):
    """The user has to fix something (install the extra, change a setting) before retrying."""


class TranscriptionConnector(Connector):
    name = "transcription"
    watches = ("transcription",)

    def __init__(
        self,
        bus: EventBus,
        status: StatusRegistry,
        settings: SettingsService,
        worker_factory: Callable[[WorkerConfig], WorkerHandle] | None = None,
        is_live: Callable[[], bool] = lambda: True,
    ) -> None:
        super().__init__(bus, status)
        self.settings = settings
        self.is_live = is_live
        self._was_live = is_live()
        bus.on_notice("live_state", self._on_live_state)
        self.worker_factory: Callable[[WorkerConfig], WorkerHandle] = worker_factory or ProcessWorker
        self.info: dict[str, Any] = {}  # the worker's last "ready" message
        self.processing = False
        self._force_cpu = False

    def configured(self) -> str | None:
        if not self.settings.transcription.enabled:
            return "Turned off in Settings, Transcription"
        if self.settings.transcription.only_while_live and not self.is_live():
            return "Waiting for the stream to go live"
        return None

    def worker_config(self) -> WorkerConfig:
        s = self.settings.transcription
        light = s.light_gpu  # less GPU memory and work, so games keep their frame rate
        return WorkerConfig(
            model=s.model, device=s.device, language=s.language, input_device=s.input_device,
            beam_size=1 if light else s.beam_size, vad_threshold=s.vad_threshold, min_silence_ms=s.min_silence_ms,
            max_segment_seconds=min(s.max_segment_seconds, LIGHT_MAX_SEGMENT_SECONDS) if light else s.max_segment_seconds,
            condition_on_previous_text=s.condition_on_previous_text,
            gpu_compute_type="int8_float16" if light else "float16",
            force_cpu=self._force_cpu,
        )

    async def run(self) -> None:
        if not extra_installed():
            raise SetupError(
                f"Transcription isn't installed. In the Stream Hub folder run: {INSTALL_COMMAND}, then restart Stream Hub."
            )
        self.info = {}
        worker = self.worker_factory(self.worker_config())
        stage: str | None = None
        await worker.start()
        try:
            async for msg in worker.messages():
                kind = msg.get("type")
                if kind == "loading":
                    await self.status.set(self.name, ConnectorState.CONNECTING, str(msg.get("detail") or "Loading…"))
                elif kind == "stage":
                    stage = msg.get("stage")
                elif kind == "ready":
                    stage = None
                    self.info = msg
                    await self.connected(self.ready_detail(msg))
                elif kind == "processing":
                    await self._set_processing(True, msg.get("start_ts"))
                elif kind == "segment":
                    await self._publish(msg)
                elif kind == "idle":
                    await self._set_processing(False)
                elif kind == "error":
                    message = str(msg.get("message") or "The transcriber failed")
                    if msg.get("fatal"):
                        raise SetupError(message)
                    raise ConnectionError(message)
            if stage == "gpu_warmup" and not self._force_cpu:
                self._force_cpu = True
                raise ConnectionError("The transcriber crashed while starting on the GPU. Trying the CPU next")
            code = worker.returncode
            detail = f" (exit code {code})" if code is not None else ""
            last = worker.last_stderr[-1:] if worker.last_stderr else []
            raise ConnectionError(f"The transcriber stopped unexpectedly{detail}" + (f": {last[0]}" if last else ""))
        finally:
            await self._set_processing(False)
            await worker.stop()

    @staticmethod
    def ready_detail(msg: dict[str, Any]) -> str:
        gpu = msg.get("gpu") or {}
        where = (gpu.get("name") or "GPU") if msg.get("device") == "cuda" else "CPU"
        detail = f"{msg.get('model')} on {where} · {msg.get('input') or 'default input'}"
        if msg.get("warning"):
            detail += f". {msg['warning']}"
        return detail

    def is_hidden(self, avg_logprob: float | None, no_speech_prob: float | None) -> bool:
        s = self.settings.transcription
        return bool(
            (no_speech_prob is not None and no_speech_prob > s.hide_no_speech_above)
            or (avg_logprob is not None and avg_logprob < s.hide_logprob_below)
        )

    async def _publish(self, msg: dict[str, Any]) -> None:
        text = str(msg.get("text") or "").strip()
        start = msg.get("start_ts")
        if not text or not start:
            return
        logprob, no_speech = msg.get("avg_logprob"), msg.get("no_speech_prob")
        event = HubEvent(
            ts=parse_iso(start),
            platform=Platform.HUB,
            kind=EventKind.TRANSCRIPT,
            payload={
                "text": text,
                "end_ts": msg.get("end_ts"),
                "words": msg.get("words") or [],
                "avg_logprob": logprob,
                "no_speech_prob": no_speech,
                "hidden": self.is_hidden(logprob, no_speech),
            },
        )
        await self.bus.publish(event)

    async def _set_processing(self, processing: bool, since: str | None = None) -> None:
        if processing == self.processing:
            return
        self.processing = processing
        await self.bus.notify("transcription", {"processing": processing, "since": since})

    async def _on_settings_changed(self, data: dict[str, Any]) -> None:
        if data.get("section") in self.watches and WORKER_FIELDS & set(data.get("changed", ())):
            self._force_cpu = False
            self.log.info("Transcription settings changed; restarting the transcriber")
            self.request_restart()

    async def _on_live_state(self, data: dict[str, Any]) -> None:
        live = self.is_live()
        if live == self._was_live:
            return
        self._was_live = live
        if self.settings.transcription.enabled and self.settings.transcription.only_while_live:
            self.log.info("Stream %s; %s the transcriber", "live" if live else "offline", "starting" if live else "stopping")
            self.request_restart()
