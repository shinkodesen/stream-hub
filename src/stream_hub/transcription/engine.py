"""Speech-to-text engines and choosing where to run them.

``Engine.transcribe(audio, prompt)`` takes 16 kHz float32 audio for one
phrase and returns final segments with times relative to the audio start.
``WhisperEngine`` wraps faster-whisper; tests use ``fakes.FakeEngine``.

Imported only in the worker process.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .protocol import WorkerConfig

log = logging.getLogger(__name__)

CPU_MODEL_EN = "small.en"
CPU_MODEL_MULTI = "small"


@dataclass
class EngineWord:
    word: str
    start: float
    end: float
    probability: float


@dataclass
class EngineSegment:
    start: float  # seconds from the phrase start
    end: float
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    words: list[EngineWord] = field(default_factory=list)


class Engine(Protocol):
    model: str
    device: str
    compute_type: str

    def transcribe(self, audio: Any, prompt: str | None = None) -> list[EngineSegment]: ...


class WhisperEngine:
    def __init__(self, model: str, device: str, compute_type: str, *, beam_size: int = 5,
                 language: str = "", condition_on_previous_text: bool = True) -> None:
        from faster_whisper import WhisperModel

        self.model, self.device, self.compute_type = model, device, compute_type
        self.beam_size = beam_size
        self.language = language or None
        self.condition = condition_on_previous_text
        self._model = WhisperModel(model, device=device, compute_type=compute_type)

    def transcribe(self, audio: Any, prompt: str | None = None) -> list[EngineSegment]:
        segments, _info = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=self.beam_size,
            word_timestamps=True,
            vad_filter=False,  # phrases are already cut by the VAD
            condition_on_previous_text=self.condition,
            initial_prompt=prompt if self.condition else None,
        )
        return [
            EngineSegment(
                start=float(s.start), end=float(s.end), text=s.text.strip(),
                avg_logprob=float(s.avg_logprob), no_speech_prob=float(s.no_speech_prob),
                words=[EngineWord(w.word, float(w.start), float(w.end), float(w.probability)) for w in (s.words or [])],
            )
            for s in segments
        ]

    def warm_up(self) -> None:
        """Run the model once, so missing CUDA libraries show up now rather than mid-stream."""
        import numpy as np

        self.transcribe(np.zeros(16000, dtype=np.float32))


def cpu_model_for(language: str) -> str:
    """small.en is English only; other languages (and detection) need the multilingual model."""
    return CPU_MODEL_EN if language == "en" else CPU_MODEL_MULTI


def load_engine(
    cfg: WorkerConfig,
    emit: Callable[[dict[str, Any]], None],
    *,
    factory: Callable[..., Any] = WhisperEngine,
    gpu_check: Callable[[], dict[str, Any]] | None = None,
) -> tuple[Any, dict[str, Any], str | None]:
    """Load the engine on the GPU if possible, else on the CPU. Returns (engine, gpu info, warning)."""
    if gpu_check is None:
        from .gpu import gpu_check as gpu_check
    common = {"beam_size": cfg.beam_size, "language": cfg.language,
              "condition_on_previous_text": cfg.condition_on_previous_text}
    gpu: dict[str, Any] = {}
    warning: str | None = None

    if cfg.device != "cpu":
        if cfg.force_cpu:
            warning = ("The transcriber crashed while starting on the GPU, so it's using the CPU. "
                       "Updating the NVIDIA driver usually fixes this.")
        else:
            gpu = gpu_check()
            if gpu.get("cuda_devices"):
                emit({"type": "loading", "detail": f"Loading {cfg.model} on the GPU (the first time downloads it)…"})
                try:
                    engine = factory(cfg.model, "cuda", cfg.gpu_compute_type, **common)
                    emit({"type": "stage", "stage": "gpu_warmup"})
                    engine.warm_up()
                    return engine, gpu, None
                except Exception as exc:  # noqa: BLE001 - fall back to the CPU
                    log.warning("GPU engine failed", exc_info=True)
                    warning = f"Couldn't use the GPU ({exc}). Using the CPU instead, which is less accurate."
            else:
                warning = f"{gpu.get('error') or 'No CUDA GPU found.'} Using the CPU instead, which is less accurate."

    model = cpu_model_for(cfg.language)
    emit({"type": "loading", "detail": f"Loading {model} on the CPU (the first time downloads it)…"})
    try:
        engine = factory(model, "cpu", "int8", **common)
    except Exception as exc:  # e.g. no internet for the first download: retried with backoff
        raise RuntimeError(f"Couldn't load the speech model {model}: {exc}") from exc
    return engine, gpu, warning
