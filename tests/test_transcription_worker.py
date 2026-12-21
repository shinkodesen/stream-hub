"""Transcription worker pieces: clock, phrase splitting, pipeline, engine choice
and the worker process itself, all with fake audio and a fake engine."""

import asyncio
import threading
import time
from datetime import datetime, timezone

import numpy as np
import pytest

from stream_hub.transcription.audio import Resampler
from stream_hub.transcription.bridge import ProcessWorker
from stream_hub.transcription.clock import CaptureClock
from stream_hub.transcription.engine import EngineSegment, load_engine
from stream_hub.transcription.fakes import FakeAudioSource, FakeEngine
from stream_hub.transcription.pipeline import iso_from_epoch, run_pipeline
from stream_hub.transcription.protocol import WorkerConfig
from stream_hub.transcription.segmenter import EnergyDetector, PhraseSegmenter

SR = 16000
ANCHOR = datetime(2026, 12, 6, 19, 2, 8, tzinfo=timezone.utc).timestamp()


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR), dtype=np.float32)


def feed_all(seg: PhraseSegmenter, audio: np.ndarray, start: int = 0, block: int = 1600):
    out = []
    for i in range(0, len(audio), block):
        out += seg.feed(audio[i : i + block], start + i)
    return out


# ----- clock -------------------------------------------------------------------


def test_clock_anchors_and_resyncs_with_median():
    clock = CaptureClock(SR, resync_seconds=10)
    clock.observe(0, 1000.0)
    assert clock.wall_at(SR * 5) == pytest.approx(1005.0)

    # The sound card runs slightly slow: real time is 0.1 s ahead after 20 s.
    # A single jittery observation doesn't move the anchor (median).
    for k in range(1, 21):
        jitter = 0.5 if k == 7 else 0.0
        clock.observe(SR * k, 1000.0 + k + 0.1 + jitter)
    assert clock.wall_at(SR * 30) == pytest.approx(1030.1, abs=0.01)

    clock.reset()
    with pytest.raises(RuntimeError):
        clock.wall_at(0)
    clock.observe(SR, 2001.0)
    assert clock.wall_at(0) == pytest.approx(2000.0)


# ----- phrase splitting ----------------------------------------------------------


def test_segmenter_splits_on_silence():
    seg = PhraseSegmenter(EnergyDetector(min_silence_ms=500), min_silence_ms=500, pad_ms=200)
    audio = np.concatenate([silence(1), tone(1.5), silence(0.3), tone(0.5), silence(1.0), tone(1), silence(1)])
    phrases = feed_all(seg, audio, start=SR * 100)
    # The 0.3 s pause is shorter than the minimum silence, so it stays one phrase.
    assert len(phrases) == 2
    first, second = phrases
    assert first.start == pytest.approx(SR * 100 + SR * 1 - SR * 0.2, abs=600)
    assert first.end - first.start == pytest.approx(SR * (1.5 + 0.3 + 0.5 + 0.4), abs=1100)
    assert len(first.audio) == first.end - first.start
    assert second.start >= first.end
    assert second.start == pytest.approx(SR * 100 + SR * 4.3 - SR * 0.2, abs=600)
    assert seg.flush() == []


def test_segmenter_cuts_long_speech_and_flushes():
    seg = PhraseSegmenter(EnergyDetector(), min_silence_ms=500, max_segment_seconds=5, pad_ms=0)
    phrases = feed_all(seg, tone(12))
    assert len(phrases) == 2
    assert all(p.end - p.start <= SR * 5.6 for p in phrases)
    assert phrases[1].start == phrases[0].end  # no audio lost or repeated
    rest = seg.flush()
    assert len(rest) == 1 and rest[0].end == SR * 12


def test_segmenter_finishes_speech_at_a_gap():
    seg = PhraseSegmenter(EnergyDetector(), min_silence_ms=500)
    assert feed_all(seg, np.concatenate([silence(0.5), tone(1)])) == []
    # Samples were lost: offsets jump, so the speech before the gap is finished.
    after = seg.feed(silence(0.1), SR * 10)
    assert len(after) == 1 and after[0].end <= SR * 1.5


def test_resampler_48k_to_16k():
    r = Resampler(48000)
    t = np.arange(48000) / 48000
    x = np.sin(2 * np.pi * 440 * t).astype(np.float32)
    out = np.concatenate([r.process(x[i : i + 4800]) for i in range(0, len(x), 4800)])
    assert abs(len(out) - 16000) < 10
    # Still a 440 Hz tone: count zero crossings.
    crossings = np.sum(np.diff(np.signbit(out[100:-100]).astype(int)) != 0)
    assert crossings == pytest.approx(880 * (len(out) - 200) / 16000, rel=0.03)


# ----- pipeline -----------------------------------------------------------------


def run_fake_pipeline(phrases: list[str], wanted: int, **engine_kw):
    source = FakeAudioSource(len(phrases), speed=200, anchor=ANCHOR)
    engine = FakeEngine(phrases, **engine_kw)
    seg = PhraseSegmenter(EnergyDetector(), min_silence_ms=500)
    out: list[dict] = []
    stop = threading.Event()

    def emit(msg: dict) -> None:
        out.append(msg)
        if sum(m["type"] == "idle" for m in out) >= wanted:
            stop.set()

    source.start()
    t = threading.Thread(target=run_pipeline, args=(source, seg, engine, emit, stop), daemon=True)
    t.start()
    t.join(10)
    stop.set()
    assert not t.is_alive()
    return out, engine


def test_pipeline_emits_capture_anchored_segments():
    out, engine = run_fake_pipeline(["alright chat", "thanks for the follow"], wanted=2)
    assert [m["type"] for m in out] == ["processing", "segment", "idle"] * 2
    first, second = out[1], out[4]
    assert first["text"] == "alright chat"
    # Phrase 1's tone starts 0.5 s after sample 0; padding starts the phrase 0.2 s earlier.
    start = datetime.fromisoformat(first["start_ts"].replace("Z", "+00:00")).timestamp()
    assert start - ANCHOR == pytest.approx(0.3, abs=0.05)
    start2 = datetime.fromisoformat(second["start_ts"].replace("Z", "+00:00")).timestamp()
    assert start2 - ANCHOR == pytest.approx(2.3, abs=0.05)  # 0.5 lead + 1 s tone + 1 s silence - pad
    assert out[0]["start_ts"] == first["start_ts"]
    assert [w["word"] for w in first["words"]] == [" alright", " chat"]
    assert first["words"][0]["start"] == 0.0
    assert first["avg_logprob"] == -0.2 and first["no_speech_prob"] == 0.01
    # The previous phrase is passed as context.
    assert engine.calls[0][1] is None and engine.calls[1][1] == "alright chat"


def test_iso_from_epoch():
    assert iso_from_epoch(ANCHOR + 0.25) == "2026-12-06T19:02:08.250Z"


# ----- engine choice ------------------------------------------------------------


class Loader:
    def __init__(self, fail_on: str | None = None, warm_fail: bool = False):
        self.fail_on, self.warm_fail = fail_on, warm_fail
        self.loaded: list[tuple[str, str, str]] = []

    def __call__(self, model, device, compute_type, **kw):
        if device == self.fail_on:
            raise RuntimeError("cuDNN not found")
        self.loaded.append((model, device, compute_type))
        engine = FakeEngine([], model=model, device=device, compute_type=compute_type)
        if self.warm_fail:
            def boom():
                raise RuntimeError("cublas64_12.dll missing")
            engine.warm_up = boom  # type: ignore[method-assign]
        return engine


GPU = {"cuda_devices": 1, "name": "NVIDIA GeForce RTX 4070"}
NO_GPU = {"cuda_devices": 0, "name": None, "error": "No CUDA device found."}


def test_engine_uses_gpu_when_available():
    msgs: list[dict] = []
    loader = Loader()
    engine, gpu, warning = load_engine(WorkerConfig(), msgs.append, factory=loader, gpu_check=lambda: GPU)
    assert loader.loaded == [("large-v3-turbo", "cuda", "float16")]
    assert warning is None and gpu["name"].startswith("NVIDIA")
    assert {"type": "stage", "stage": "gpu_warmup"} in msgs


@pytest.mark.parametrize(
    ("cfg", "gpu", "loader", "model", "warned"),
    [
        (WorkerConfig(), NO_GPU, Loader(), "small.en", "No CUDA device found."),
        (WorkerConfig(), GPU, Loader(fail_on="cuda"), "small.en", "cuDNN not found"),
        (WorkerConfig(), GPU, Loader(warm_fail=True), "small.en", "cublas64_12.dll"),
        (WorkerConfig(force_cpu=True), GPU, Loader(), "small.en", "crashed"),
        (WorkerConfig(device="cpu"), GPU, Loader(), "small.en", None),
        (WorkerConfig(device="cpu", language="de"), GPU, Loader(), "small", None),
        (WorkerConfig(language=""), NO_GPU, Loader(), "small", "No CUDA"),
    ],
)
def test_engine_falls_back_to_cpu(cfg, gpu, loader, model, warned):
    engine, _, warning = load_engine(cfg, lambda m: None, factory=loader, gpu_check=lambda: gpu)
    assert (engine.model, engine.device, engine.compute_type) == (model, "cpu", "int8")
    if warned is None:
        assert warning is None
    else:
        assert warned in warning and "CPU" in warning


def test_engine_uses_lighter_gpu_precision():
    loader = Loader()
    load_engine(WorkerConfig(gpu_compute_type="int8_float16"), lambda m: None, factory=loader, gpu_check=lambda: GPU)
    assert loader.loaded == [("large-v3-turbo", "cuda", "int8_float16")]


def test_engine_segment_defaults():
    assert EngineSegment(0, 1, "hi").words == []


# ----- the worker process -------------------------------------------------------


async def collect(worker: ProcessWorker, until: str, count: int = 1, timeout: float = 30) -> list[dict]:
    out: list[dict] = []

    async def read():
        async for msg in worker.messages():
            out.append(msg)
            if sum(m["type"] == until for m in out) >= count:
                return

    await asyncio.wait_for(read(), timeout)
    return out


async def test_worker_process_sends_segments_and_stops_promptly():
    cfg = WorkerConfig(fake={"phrases": ["hello there", "second phrase"], "speed": 20, "anchor": ANCHOR})
    worker = ProcessWorker(cfg)
    await worker.start()
    try:
        msgs = await collect(worker, "segment", 2)
    finally:
        t0 = time.monotonic()
        await worker.stop()
        assert time.monotonic() - t0 < 3
    types = [m["type"] for m in msgs]
    assert types[0] == "ready" and msgs[0]["input"] == "Fake microphone"
    assert [m["text"] for m in msgs if m["type"] == "segment"] == ["hello there", "second phrase"]
    assert types.index("processing") < types.index("segment")
    assert worker.returncode is not None  # ended


async def test_worker_process_crash_ends_messages():
    cfg = WorkerConfig(fake={"phrases": ["one", "two"], "speed": 50, "crash_after": 1})
    worker = ProcessWorker(cfg)
    await worker.start()
    try:
        msgs = await asyncio.wait_for(_all(worker), 30)
    finally:
        await worker.stop()
    assert [m["text"] for m in msgs if m["type"] == "segment"] == ["one"]
    assert worker.returncode == 3


async def _all(worker: ProcessWorker) -> list[dict]:
    return [m async for m in worker.messages()]


def test_worker_exits_when_the_hub_process_dies():
    """A stand-in hub starts the worker and dies; the worker must not linger."""
    import subprocess
    import sys

    hub_script = (
        "import os, subprocess, sys\n"
        "from stream_hub.transcription.protocol import WorkerConfig\n"
        "cfg = WorkerConfig(parent_pid=os.getpid(), fake={'phrases': ['x'], 'speed': 1})\n"
        "p = subprocess.Popen([sys.executable, '-m', 'stream_hub.transcription.worker'], stdin=subprocess.PIPE)\n"
        "p.stdin.write(cfg.to_json().encode() + bytes([10])); p.stdin.flush()\n"
        "line = sys.stdin.readline()\n"  # wait until the test has seen the worker start
        "os._exit(0)\n"
    )
    hub = subprocess.Popen([sys.executable, "-c", hub_script], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert hub.stdin and hub.stdout
    try:
        first = hub.stdout.readline()  # the worker shares the stand-in hub's stdout
        assert b'"ready"' in first
        hub.stdin.write(b"die\n")
        hub.stdin.flush()
        done = threading.Event()

        def drain():
            hub.stdout.read()  # EOF once every process holding the pipe has exited
            done.set()

        threading.Thread(target=drain, daemon=True).start()
        assert done.wait(15), "worker kept running after the hub died"
    finally:
        hub.kill()
