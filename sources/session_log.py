"""Copy a session's console output into a timestamped log file.

A long Ender night outgrows the Terminal's scrollback, and its output carries
no clock, so neither a stall nor a slow step can be measured afterwards
(26 Nov).  `start` keeps printing to the console unchanged and also writes
every line, stamped with the time, under the private state directory.
"""
from __future__ import annotations

import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import TextIO

from . import config_paths


class _Tee:
    def __init__(self, console: TextIO, log: TextIO, lock: threading.Lock):
        self._console = console
        self._log = log
        self._lock = lock
        self._fresh = True

    def write(self, text: str) -> int:
        written = self._console.write(text)
        with self._lock:
            for piece in text.splitlines(keepends=True):
                if self._fresh:
                    self._log.write(datetime.now().strftime("%H:%M:%S "))
                self._log.write(piece)
                self._fresh = piece.endswith("\n")
            self._log.flush()
        return written

    def flush(self) -> None:
        self._console.flush()

    def __getattr__(self, name):
        return getattr(self._console, name)


def start(name: str) -> Path:
    """Tee stdout and stderr into logs/<name>-<date>-<time>.log; return its path."""
    folder = config_paths.state_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.log"
    log = path.open("a", encoding="utf-8", buffering=1)
    lock = threading.Lock()
    sys.stdout = _Tee(sys.stdout, log, lock)
    sys.stderr = _Tee(sys.stderr, log, lock)
    print(f"[{name}] log: {path}", flush=True)
    return path
