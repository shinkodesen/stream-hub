"""Transcription worker process: ``python -m stream_hub.transcription.worker``.

Started and supervised by the hub (see bridge.py and protocol.py). Reads its
config as one JSON line on stdin. The hub stops it by ending the process;
there's nothing to save, and the OS frees the GPU memory. If the hub itself
dies, a watcher thread notices and exits, so the worker never lingers holding
GPU memory.

It deliberately doesn't keep reading stdin: on Windows a thread blocked
reading a pipe stalls DLL loading (numpy, CUDA) in other threads.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from typing import Any

from .protocol import SAMPLE_RATE, SetupProblem, WorkerConfig

log = logging.getLogger("stream_hub.transcription.worker")


def _watch_parent(parent_pid: int) -> None:
    """Exit when the hub process ends."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        synchronize = 0x00100000
        handle = kernel32.OpenProcess(synchronize, False, parent_pid)
        if handle:
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
            os._exit(0)
        return
    import time

    while os.getppid() == parent_pid:
        time.sleep(1.0)
    os._exit(0)


def build(cfg: WorkerConfig, emit: Any) -> tuple[Any, Any, Any, dict[str, Any], Any]:
    """Create (source, segmenter, engine, ready message, on_phrase) for the config."""
    from .segmenter import EnergyDetector, PhraseSegmenter

    if cfg.fake is not None:
        from .fakes import FakeAudioSource, FakeEngine

        f = cfg.fake
        phrases = list(f.get("phrases", []))
        source = FakeAudioSource(
            len(phrases), f.get("speech_seconds", 1.0), f.get("silence_seconds", 1.0),
            f.get("speed", 20.0), f.get("anchor"),
        )
        detector: Any = EnergyDetector(min_silence_ms=cfg.min_silence_ms)
        engine: Any = FakeEngine(phrases, f.get("scores"))
        crash_after = f.get("crash_after")

        def on_phrase(n: int) -> None:
            if crash_after is not None and n >= crash_after:
                sys.stderr.flush()
                os._exit(3)

        gpu: dict[str, Any] = {"cuda_devices": 0, "name": None}
        warning = f.get("warning")
    else:
        from . import INSTALL_COMMAND, missing_modules

        if missing_modules():
            raise SetupProblem(f"Transcription isn't installed. In the Stream Hub folder run: {INSTALL_COMMAND}")
        from .audio import SoundDeviceSource
        from .engine import load_engine
        from .gpu import add_cuda_dll_dirs
        from .segmenter import SileroDetector

        from .audio import find_device

        try:  # check the microphone first, so a missing one doesn't load the model every retry
            find_device(cfg.input_device)
        except LookupError as exc:
            raise RuntimeError(str(exc)) from exc
        add_cuda_dll_dirs()
        engine, gpu, warning = load_engine(cfg, emit)
        detector = SileroDetector(cfg.vad_threshold, cfg.min_silence_ms, cfg.max_segment_seconds)
        source = SoundDeviceSource(cfg.input_device)
        on_phrase = None

    segmenter = PhraseSegmenter(
        detector, sample_rate=SAMPLE_RATE, min_silence_ms=cfg.min_silence_ms,
        max_segment_seconds=cfg.max_segment_seconds,
    )
    ready = {"type": "ready", "model": engine.model, "device": engine.device, "compute_type": engine.compute_type,
             "gpu": gpu, "warning": warning}
    return source, segmenter, engine, ready, on_phrase


def run_worker(cfg: WorkerConfig, emit: Any, stop: threading.Event) -> None:
    from .pipeline import run_pipeline

    source, segmenter, engine, ready, on_phrase = build(cfg, emit)
    if stop.is_set():
        return
    try:
        source.start()
    except LookupError as exc:  # microphone missing: may come back, so retry
        raise RuntimeError(str(exc)) from exc
    try:
        emit({**ready, "input": source.name})
        run_pipeline(source, segmenter, engine, emit, stop, on_phrase=on_phrase)
    finally:
        source.stop()


def main() -> None:
    # Keep stdout for the protocol; anything else printing (libraries, C code) goes to stderr.
    proto = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    lock = threading.Lock()

    def emit(msg: dict[str, Any]) -> None:
        with lock:
            proto.write(json.dumps(msg) + "\n")
            proto.flush()

    code = 0
    try:
        cfg = WorkerConfig.from_json(sys.stdin.readline() or "{}")
        if cfg.parent_pid:
            threading.Thread(target=_watch_parent, args=(cfg.parent_pid,), name="parent-watch", daemon=True).start()
        run_worker(cfg, emit, threading.Event())
    except SetupProblem as exc:
        emit({"type": "error", "message": str(exc), "fatal": True})
        code = 2
    except Exception as exc:  # noqa: BLE001 - report every failure to the hub
        log.exception("Transcriber failed")
        emit({"type": "error", "message": str(exc) or exc.__class__.__name__, "fatal": False})
        code = 1
    finally:
        try:
            proto.flush()
        except OSError:
            pass
    sys.stderr.flush()
    # Skip interpreter teardown: CUDA and PortAudio shutdown can hang on Windows.
    os._exit(code)


if __name__ == "__main__":
    main()
