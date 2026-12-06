"""Run the worker as a child process and talk to it (see protocol.py).

Uses ``subprocess.Popen`` with reader threads rather than asyncio
subprocesses, so it works on any event loop. Every wait is bounded:
``stop()`` ends the process and waits briefly for it to go.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import subprocess
import sys
import threading
from collections import deque
from collections.abc import AsyncIterator
from typing import IO, Any, Protocol

from .protocol import WorkerConfig

log = logging.getLogger("stream_hub.transcription.worker")

STOP_WAIT_SECONDS = 3.0


class WorkerHandle(Protocol):
    returncode: int | None
    last_stderr: list[str]

    async def start(self) -> None: ...
    def messages(self) -> AsyncIterator[dict[str, Any]]: ...
    async def stop(self) -> None: ...


class ProcessWorker:
    def __init__(self, config: WorkerConfig, python: str | None = None) -> None:
        self.config = config
        self.python = python or sys.executable
        self.returncode: int | None = None
        self.last_stderr: list[str] = []
        self._proc: subprocess.Popen[bytes] | None = None
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._stderr: deque[str] = deque(maxlen=20)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        self._proc = subprocess.Popen(
            [self.python, "-m", "stream_hub.transcription.worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert self._proc.stdin and self._proc.stdout and self._proc.stderr
        config = dataclasses.replace(self.config, parent_pid=os.getpid())
        try:
            self._proc.stdin.write((config.to_json() + "\n").encode())
            self._proc.stdin.flush()
        except OSError:
            pass  # it already exited; messages() will report that
        for target, args, name in (
            (self._read_stdout, (self._proc.stdout, loop), "transcriber-stdout"),
            (self._read_stderr, (self._proc.stderr,), "transcriber-stderr"),
        ):
            threading.Thread(target=target, args=args, daemon=True, name=name).start()
        log.info("Transcriber started (pid %d)", self._proc.pid)

    def _read_stdout(self, stream: IO[bytes], loop: asyncio.AbstractEventLoop) -> None:
        def put(item: dict[str, Any] | None) -> None:
            with contextlib.suppress(RuntimeError):  # loop closed during shutdown
                loop.call_soon_threadsafe(self._queue.put_nowait, item)

        try:
            for raw in stream:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    log.info("%s", line)
                    continue
                if isinstance(msg, dict):
                    put(msg)
        except (OSError, ValueError):
            pass
        put(None)

    def _read_stderr(self, stream: IO[bytes]) -> None:
        try:
            for raw in stream:
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    self._stderr.append(line)
                    log.info("%s", line)
        except (OSError, ValueError):
            pass

    async def messages(self) -> AsyncIterator[dict[str, Any]]:
        """Worker messages until its output ends (it exited)."""
        while True:
            msg = await self._queue.get()
            if msg is None:
                break
            yield msg
        proc = self._proc
        if proc is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.returncode = await asyncio.to_thread(proc.wait, STOP_WAIT_SECONDS)
        self.last_stderr = list(self._stderr)

    async def stop(self) -> None:
        """End the worker. Nothing in it needs saving, so it isn't asked nicely."""
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    await asyncio.to_thread(proc.wait, STOP_WAIT_SECONDS)
        finally:
            self.returncode = proc.poll()
            self.last_stderr = list(self._stderr)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                with contextlib.suppress(Exception):
                    if stream is not None:
                        stream.close()
