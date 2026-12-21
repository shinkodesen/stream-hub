"""What the hub and the worker process say to each other.

The hub starts ``python -m stream_hub.transcription.worker`` and writes one
JSON line with the ``WorkerConfig``. The worker answers with JSON lines on
stdout; its logs go to stderr. The hub stops it by ending the process, and
the worker exits by itself if the hub process goes away.

Worker messages (times are UTC ISO-8601 strings):

- ``{"type": "loading", "detail"}``: loading the model (the first run downloads it).
- ``{"type": "stage", "stage": "gpu_warmup"}``: about to run the model on the GPU.
  If the process dies here, the hub restarts it on the CPU.
- ``{"type": "ready", "model", "device", "compute_type", "input", "gpu", "warning"}``
- ``{"type": "processing", "start_ts", "end_ts"}``: a phrase was cut and is being transcribed.
- ``{"type": "segment", "start_ts", "end_ts", "text", "words", "avg_logprob", "no_speech_prob"}``
  Final segments only. ``words`` is a list of ``{"word", "start", "end", "p"}``
  with times in seconds from the segment start.
- ``{"type": "idle"}``: the phrase is done (it may have produced no segments).
- ``{"type": "error", "message", "fatal"}``: the worker is exiting. ``fatal``
  means retrying won't help until the user changes something.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any

SAMPLE_RATE = 16000


@dataclass
class WorkerConfig:
    model: str = "large-v3-turbo"
    device: str = "auto"  # auto | cuda | cpu
    language: str = "en"  # empty: detect
    input_device: str = ""  # "Name (Host API)"; empty: Windows default input
    beam_size: int = 5
    vad_threshold: float = 0.5
    min_silence_ms: int = 500
    max_segment_seconds: int = 30
    condition_on_previous_text: bool = True
    gpu_compute_type: str = "float16"  # "int8_float16" in the lighter GPU mode
    force_cpu: bool = False  # set by the hub after the GPU crashed the worker
    parent_pid: int | None = None  # the hub; the worker exits when it's gone
    # Test-only: run with fake audio, VAD and engine (see transcription/fakes.py).
    fake: dict[str, Any] | None = field(default=None)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, line: str) -> WorkerConfig:
        data = json.loads(line)
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


class SetupProblem(Exception):
    """A problem the user has to fix (missing package, bad setting); retrying won't help."""
