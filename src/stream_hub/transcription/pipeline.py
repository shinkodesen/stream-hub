"""The worker's main loop: audio blocks → phrases → final segments.

Timestamps are capture-anchored: a segment starts at
``clock.wall_at(phrase.start) + segment.start``, so however long the model
takes, the time is when you said it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

Emit = Callable[[dict[str, Any]], None]
PROMPT_CHARS = 200


def iso_from_epoch(t: float) -> str:
    dt = datetime.fromtimestamp(t, timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def run_pipeline(
    source: Any,
    segmenter: Any,
    engine: Any,
    emit: Emit,
    stop: threading.Event,
    *,
    sample_rate: int = 16000,
    on_phrase: Callable[[int], None] | None = None,
) -> None:
    """Run until ``stop`` is set. The source must already be started."""
    prompt: str | None = None
    phrases = 0
    while not stop.is_set():
        block = source.read(timeout=0.1)
        if block is None:
            continue
        for phrase in segmenter.feed(block.samples, block.offset):
            if stop.is_set():
                return
            start = source.clock.wall_at(phrase.start)
            emit({"type": "processing", "start_ts": iso_from_epoch(start),
                  "end_ts": iso_from_epoch(source.clock.wall_at(phrase.end))})
            segments = engine.transcribe(phrase.audio, prompt)
            texts = []
            for seg in segments:
                text = seg.text.strip()
                if not text:
                    continue
                texts.append(text)
                emit(
                    {
                        "type": "segment",
                        "start_ts": iso_from_epoch(start + seg.start),
                        "end_ts": iso_from_epoch(start + seg.end),
                        "text": text,
                        "words": [
                            {"word": w.word, "start": round(w.start - seg.start, 3),
                             "end": round(w.end - seg.start, 3), "p": round(w.probability, 3)}
                            for w in seg.words
                        ],
                        "avg_logprob": seg.avg_logprob,
                        "no_speech_prob": seg.no_speech_prob,
                    }
                )
            emit({"type": "idle"})
            if texts:
                prompt = " ".join(texts)[-PROMPT_CHARS:]
            phrases += 1
            if on_phrase is not None:
                on_phrase(phrases)
