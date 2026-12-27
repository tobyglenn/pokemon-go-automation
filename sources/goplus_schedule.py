"""Host-local GO Plus deadlines shared by routine workers for the same phone."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import time

from . import config_paths

HOLD_SECONDS = 3600.0
RETRY_SECONDS = 300.0
# A link someone made by hand has an unknown age. Each look restarts the battle
# worker (2-3 minutes), so every 5 minutes ate half the oneplus's GBL (22 Dec 2026).
CONNECTED_RECHECK_SECONDS = 900.0
FAILURE_BACKOFF_SECONDS = (RETRY_SECONDS, HOLD_SECONDS)
WORKER_ENV = "POGO_ROUTINE_GOPLUS"
CHECKPOINT = "GO Plus reconnect due; pausing before the next battle"


def _path(name: str) -> Path:
    key = hashlib.sha256(name.encode()).hexdigest()
    return config_paths.state_dir() / "goplus-deadlines" / key


def _failures_path(name: str) -> Path:
    return _path(name).with_suffix(".failures")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def clear_failures(name: str) -> None:
    try:
        _failures_path(name).unlink(missing_ok=True)
    except OSError:
        pass


def seconds_left(name: str) -> float:
    try:
        due = float(_path(name).read_text())
    except (OSError, ValueError):
        return 0.0
    return max(0.0, min(HOLD_SECONDS, due - time.time()))


def record(name: str, delay: float, *, clear: bool = True) -> None:
    _write_text(_path(name), str(time.time() + delay))
    if clear:
        clear_failures(name)


def record_failure(name: str) -> float:
    """Record a failed Go Plus attempt with increasing cooldown up to 1 hour."""
    fpath = _failures_path(name)
    try:
        count = int(fpath.read_text().strip())
    except (OSError, ValueError):
        count = 0
    count = max(0, count) + 1
    _write_text(fpath, str(count))
    delay = FAILURE_BACKOFF_SECONDS[min(count - 1, len(FAILURE_BACKOFF_SECONDS) - 1)]
    record(name, delay, clear=False)
    return delay


def worker_due() -> bool:
    name = os.getenv(WORKER_ENV)
    return bool(name and seconds_left(name) <= 0)
