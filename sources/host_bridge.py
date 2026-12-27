"""Authenticated local & LAN host bridge for the PoGO Fleet macOS app.

Each computer running PoGO Fleet launches one instance of this daemon:

- Polls locally attached Android (ADB) and iOS (devicectl/usbmux) phones,
  merges them with private `pokemon-fleet.yaml` and per-device lock files,
  and exposes live device & job status over authenticated HTTP (`/v1/status`).
- Launches, streams logs from, and gracefully stops local or fleet-wide
  automation commands (`/v1/jobs`).
- Accepts authenticated peer-app worker tunnels (`POST /v1/exec` with
  `Upgrade: pogo-exec`) so another Mac's PoGO Fleet app can run cross-host
  commands (`starter`, `ender`, `priority_trade`, `collect_trades`,
  `special_trade`, `meltan`, `device_owners`, `remote_target`, etc.) directly
  through the running apps with zero SSH required.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
from . import file_lock as fcntl
import hashlib
import heapq
import hmac
import json
import math
import os
from .process_liveness import check_pid
import re
import secrets
import shutil
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator, Sequence, TypeVar
from urllib.parse import parse_qs, unquote, urlparse

from . import bridge_client, config_paths, device_owners, fleet_entrypoint, pokemon_fleet, throw_tuning

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_CONFIG_NAME = "fleet-bridge.json"
ACTIVE_PEERS_REL = Path("fleet") / "active-peers.json"
JOBS_DIR_REL = Path("fleet") / "jobs"
DEFAULT_PORT = 8795
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_RECENT_JOBS = 40
SCAN_INTERVAL_SECONDS = 4.0
JOB_STOP_GRACE_SECONDS = 12.0
_ProbeResult = TypeVar("_ProbeResult")

# Public workflow scripts that the UI may launch via POST /v1/jobs.
ALLOWED_SCRIPTS: frozenset[str] = frozenset(
    {
        "starter.py",
        "ender.py",
        "play.py",
        "buddy.py",
        "gift.py",
        "catch.py",
        "gbl.py",
        "gbl_day.py",
        "goplus.py",
        "trade.py",
        "daily_trade.py",
        "priority_trade.py",
        "special_trade.py",
        "collect_trades.py",
        "storage_favorites.py",
        "storage_clean.py",
        "raidspend.py",
        "research.py",
        "meltan.py",
        "add_friends.py",
        "remove_friends.py",
        "luckytrash.py",
        "clear_pokemon.py",
        "scripts/fleet.py",
        "scripts/berry.py",
        "scripts/battle.py",
        "scripts/raid_prep.py",
        "scripts/tag_living_dex.py",
        "scripts/tag_spare_legendaries.py",
        "scripts/excellent_throw.py",
        "scripts/gbl_evaluator.py",
        "scripts/inventory_scanner_ios.py",
    }
)

# These tools work on this host by default and do not parse the fleet
# coordinator's --local marker. The local transport still applies to them.
LOCAL_WITHOUT_FLAG = frozenset({
    "storage_clean.py",
    "scripts/raid_prep.py",
    "scripts/tag_living_dex.py",
    "scripts/tag_spare_legendaries.py",
    "scripts/excellent_throw.py",
    "scripts/gbl_evaluator.py",
    "scripts/inventory_scanner_ios.py",
})


def bridge_config_path() -> Path:
    return config_paths.private_config_dir() / BRIDGE_CONFIG_NAME


def active_peers_path() -> Path:
    path = config_paths.state_dir() / ACTIVE_PEERS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def jobs_dir() -> Path:
    path = config_paths.state_dir() / JOBS_DIR_REL
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def load_or_create_bridge_config(path: Path | None = None) -> dict[str, Any]:
    target = path or bridge_config_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"token": secrets.token_urlsafe(32)}
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in {target}. Existing bridge settings were left unchanged.") from exc
    # A damaged existing file is not a first launch. Never quietly unpair Macs
    # by generating a replacement token over a malformed or unreadable file.
    token = data.get("token") if isinstance(data, dict) else None
    if (not isinstance(token, str) or len(token) < 16 or token != token.strip()
            or not token.isascii() or not token.isprintable()):
        raise ValueError(f"Invalid fleet token in {target}. Check the saved pairing settings.")
    changed = False
    if not isinstance(data.get("port"), int) or not (1024 <= data["port"] <= 65535):
        data["port"] = DEFAULT_PORT
        changed = True
    if not isinstance(data.get("peers"), list):
        data["peers"] = []
        changed = True
    if not isinstance(data.get("ai_backend"), str) or data["ai_backend"] not in throw_tuning.AI_BACKEND_TITLES:
        data["ai_backend"] = "auto"
        changed = True
    if changed:
        save_bridge_config(data, target)
    return data


def save_bridge_config(data: dict[str, Any], path: Path | None = None) -> None:
    target = path or bridge_config_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_private_json(target, data)


def _write_private_json(target: Path, data: dict[str, Any]) -> None:
    """Publish one complete private file even when two clients write concurrently."""
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def token_hint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _adb_detailed_models(adb_binary: str) -> dict[str, dict[str, str]] | None:
    """Read models and connection states together. Only failures need a second probe."""
    try:
        res = subprocess.run(
            [adb_binary, "devices", "-l"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or not res.stdout.startswith("List of devices attached"):
        return None
    info: dict[str, dict[str, str]] = {}
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("*"):
            continue
        serial = parts[0]
        state = parts[1]
        model = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1].replace("_", " ")
                break
        info[serial] = {"state": state, "model": model}
    return info


def _android_devices(machine: str, binary: str, ready: bool) -> tuple[dict[str, dict[str, str]], tuple[str, ...]]:
    details = _adb_detailed_models(binary) if ready else None
    if details is not None:
        return details, ()
    # Preserve compatibility with older ADB versions and the standard error
    # reporting path when the detailed listing is unavailable.
    snap = device_owners.local_snapshot(machine, platforms=("android",))
    return {serial: {"state": state, "model": ""} for serial, state in snap.android.items()}, snap.errors


def _start_probe(name: str, action: Callable[[], _ProbeResult]) -> Future[_ProbeResult]:
    # ThreadPoolExecutor joins its workers when Python exits, even on a daemon
    # scanner. A slow USB probe must not delay an idle bridge restart.
    result: Future[_ProbeResult] = Future()

    def run() -> None:
        try:
            result.set_result(action())
        except BaseException as exc:
            result.set_exception(exc)

    threading.Thread(target=run, name=f"pogo-probe-{name}", daemon=True).start()
    return result


def _probe_device_lock(spec: pokemon_fleet.DeviceSpec) -> tuple[bool, str | None]:
    """Return `(is_locked, holder_description)` without disturbing live locks."""
    lock_file = pokemon_fleet.LOCK_DIR / f"{pokemon_fleet.lock_name(spec)}.lock"
    if not lock_file.exists():
        return False, None
    try:
        with lock_file.open("a+", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                holder = pokemon_fleet.lock_holder(lock_file)
                return True, holder or "another process"
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
                return False, None
    except OSError:
        return False, None


def _short_lock_label(holder: str | None) -> str | None:
    if not holder:
        return None
    # Condense long python command lines into a readable badge label.
    match = re.search(r"(starter|ender|gift|gbl_day|gbl|catch|play|meltan|research|priority_trade|collect_trades|special_trade|daily_trade|trade|luckytrash|clear_pokemon|storage_favorites|storage_clean|raidspend|remote_target|buddy|goplus)", holder)
    if match:
        pid_match = re.search(r"pid\s+(\d+)", holder)
        pid_part = f" (pid {pid_match.group(1)})" if pid_match else ""
        return f"{match.group(1)}{pid_part}"
    return holder[:60]


def _load_private_roles() -> dict[str, Any]:
    """Read non-secret role metadata (receiver alias, trading aliases, home device)."""
    roles: dict[str, Any] = {"receiver": None, "home_device": None, "aliases": {}}
    cfg_dir = config_paths.private_config_dir()
    for name, key in (("collect-trades.json", "receiver"), ("special-trade.json", "receiver")):
        p = cfg_dir / name
        if p.is_file() and roles["receiver"] is None:
            with contextlib.suppress(OSError, ValueError):
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get(key), str):
                    roles["receiver"] = raw[key]
    meltan = cfg_dir / "meltan-box.json"
    if meltan.is_file():
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(meltan.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("home_device"), str):
                roles["home_device"] = raw["home_device"]
    ta = cfg_dir / "trading-accounts.json"
    if ta.is_file():
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(ta.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("aliases"), dict):
                roles["aliases"] = {str(k): str(v) for k, v in raw["aliases"].items()}
    return roles


def _sanitize_worker_argv(worker: Any) -> list[str]:
    if not isinstance(worker, list) or not worker or not all(isinstance(x, str) for x in worker):
        raise ValueError("worker must be a nonempty list of strings")
    # Every legitimate remote invocation in this repository runs Python with
    # `-m <module>` or `-c <snippet>` (optionally preceded by `-u`).
    allowed_first = {"-u", "-m", "-c"}
    if worker[0] not in allowed_first:
        raise ValueError(f"unsupported worker flag: {worker[0]!r}")
    if worker[0] == "-u" and (len(worker) < 3 or worker[1] not in {"-m", "-c"}):
        raise ValueError("worker must specify -m or -c")
    return list(worker)


def _read_tail(path: Path, limit: int) -> tuple[bytes, int]:
    """Read a bounded suffix, returning both bytes and their absolute file offset."""
    if limit < 0:
        raise ValueError("log limit must be nonnegative")
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - limit)
        handle.seek(start)
        data = handle.read(limit)
    if start:
        # Don't turn a partial UTF-8 character at the cut into a replacement glyph.
        skip = _skip_continuation_bytes(data, 0)
        return data[skip:], start + skip
    return data, start


def _skip_continuation_bytes(data: bytes | bytearray, start: int) -> int:
    while start < len(data) and data[start] & 0xC0 == 0x80:
        start += 1
    return start


@dataclass
class ManagedJob:
    id: str
    title: str
    script: str
    args: list[str]
    scope: str
    target_devices: list[str]
    machine: str
    started_at: float
    process: subprocess.Popen[bytes] | None = None
    ended_at: float | None = None
    returncode: int | None = None
    status: str = "running"  # running, succeeded, failed, stopped, interrupted
    stop_requested: bool = False
    log_path: Path | None = None
    meta_path: Path | None = None
    _log_loaded: bool = True
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _finished: threading.Event = field(default_factory=threading.Event)
    _log_chunks: bytearray = field(default_factory=bytearray)
    _log_trimmed: int = 0
    _persisted_size: int | None = None
    _log_writer: BinaryIO | None = field(default=None, repr=False)

    def _ensure_log_loaded_locked(self) -> None:
        if self._log_loaded:
            return
        if self.log_path is not None:
            with contextlib.suppress(OSError):
                raw, self._log_trimmed = _read_tail(self.log_path, MAX_LOG_BYTES)
                self._log_chunks = bytearray(raw)
        self._log_loaded = True

    def save_meta(self) -> None:
        if self.meta_path is None:
            return
        payload = self.to_dict()
        with contextlib.suppress(OSError):
            self.meta_path.parent.mkdir(parents=True, exist_ok=True)
            _write_private_json(self.meta_path, payload)

    def append_output(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            self._ensure_log_loaded_locked()
            self._log_chunks.extend(data)
            if len(self._log_chunks) > MAX_LOG_BYTES:
                overflow = len(self._log_chunks) - MAX_LOG_BYTES
                del self._log_chunks[:overflow]
                self._log_trimmed += overflow
            if self.log_path is not None:
                # Keep one append descriptor per live worker, but flush every
                # chunk so an abrupt process exit does not lose recent output.
                try:
                    if self._log_writer is None:
                        self.log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        if os.name == "nt" and self.log_path.is_symlink():
                            raise OSError("Refusing a linked job log")
                        flags = os.O_BINARY if os.name == "nt" else os.O_NOFOLLOW
                        fd = os.open(self.log_path, os.O_APPEND | os.O_WRONLY | os.O_CREAT | flags, 0o600)
                        self._log_writer = os.fdopen(fd, "ab")
                    self._log_writer.write(data)
                    self._log_writer.flush()
                except OSError:
                    self._close_log_locked()
                if self.process is None or self.status != "running":
                    self._close_log_locked()

    def _close_log_locked(self) -> None:
        if self._log_writer is not None:
            with contextlib.suppress(OSError):
                self._log_writer.close()
            self._log_writer = None

    def read_log(self, offset: int = 0) -> tuple[str, int]:
        with self._lock:
            self._ensure_log_loaded_locked()
            start = min(len(self._log_chunks), max(0, offset - self._log_trimmed))
            if start == 0 and self._log_trimmed:
                start = _skip_continuation_bytes(self._log_chunks, start)
            # os.read may split a multibyte character across polls. Leave its
            # bytes behind for the next poll until the worker finishes.
            text, consumed = codecs.utf_8_decode(
                memoryview(self._log_chunks)[start:], "replace", self.status != "running"
            )
            return text, self._log_trimmed + start + consumed

    def log_response(self, offset: int) -> dict[str, Any]:
        with self._lock:
            text, next_offset = self.read_log(offset)
            return {"ok": True, "job": self.to_dict(), "text": text, "next_offset": next_offset}

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            log_size = self._log_trimmed + len(self._log_chunks)
            if not self._log_loaded and self.log_path is not None:
                if self._persisted_size is None:
                    self._persisted_size = 0
                    with contextlib.suppress(OSError):
                        self._persisted_size = self.log_path.stat().st_size
                log_size = self._persisted_size
            return {
                "id": self.id,
                "title": self.title,
                "script": self.script,
                "args": list(self.args),
                "scope": self.scope,
                "target_devices": list(self.target_devices),
                "machine": self.machine,
                "status": self.status,
                "returncode": self.returncode,
                "started_at": self.started_at,
                "ended_at": self.ended_at,
                "pid": self.process.pid if self.process is not None else None,
                "log_size": log_size,
            }


@dataclass
class ActivePeerWorker:
    id: str
    origin: str
    summary: str
    started_at: float
    pid: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "origin": self.origin,
            "summary": self.summary,
            "started_at": self.started_at,
            "pid": self.pid,
        }


class BridgeState:
    """Thread-safe state shared across all HTTP requests and the USB scanner."""

    def __init__(
        self,
        *,
        token: str,
        port: int,
        host_version: str = "1.0.0",
        config_file: Path | None = None,
        jobs_storage_dir: Path | None = None,
        scan_interval: float = SCAN_INTERVAL_SECONDS,
        parent_pid: int = 0,
    ) -> None:
        self.token = token
        self.port = port
        self.host_version = host_version
        self.config_file = config_file or bridge_config_path()
        self.jobs_storage_dir = jobs_storage_dir or jobs_dir()
        self.scan_interval = scan_interval
        self.hostname = socket.gethostname().split(".", 1)[0]
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._scan_trigger = threading.Event()
        self._scan_in_progress: threading.Event | None = None
        self._parent_pid: int = max(0, int(parent_pid))
        self._detached: bool = False
        self._idle_since: float | None = None
        self._shutting_down = False
        self._pending_starts = 0
        self._jobs: dict[str, ManagedJob] = {}
        self._job_order: list[str] = []
        self._peer_workers: dict[str, ActivePeerWorker] = {}
        self._peers: dict[str, dict[str, Any]] = {}
        self._peers_mtime: int | None = None
        self._peers_lock = threading.Lock()
        self._settings_lock = threading.Lock()
        self._machine_cache: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None
        self.ai_backend: str = load_or_create_bridge_config(self.config_file).get("ai_backend", "auto")
        self._snapshot: dict[str, Any] = self._initial_snapshot()
        self._scanner_thread: threading.Thread | None = None
        self._load_persisted_jobs()

    def _load_persisted_jobs(self) -> None:
        folder = self.jobs_storage_dir
        if not folder.is_dir():
            return
        loaded: list[ManagedJob] = []
        for meta_path in folder.glob("*.json"):
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
                    continue
                job_id = raw["id"]
                if not job_id or meta_path.stem != job_id:
                    continue
                log_path = folder / f"{job_id}.log"
                if log_path.is_symlink():
                    continue
                status = str(raw.get("status") or "failed")
                was_running = status == "running"
                ended_at = raw.get("ended_at")
                if was_running:
                    status = "interrupted"
                    ended_at = ended_at or time.time()
                started_at = float(raw.get("started_at") or 0.0)
                ended_at = float(ended_at) if ended_at is not None else None
                if not math.isfinite(started_at) or (ended_at is not None and not math.isfinite(ended_at)):
                    continue  # a damaged history entry must not break the entire JSON status response
                job = ManagedJob(
                    id=job_id,
                    title=str(raw.get("title") or job_id),
                    script=str(raw.get("script") or ""),
                    args=[str(a) for a in (raw.get("args") or [])],
                    scope=str(raw.get("scope") or "app_fleet"),
                    target_devices=[str(t) for t in (raw.get("target_devices") or [])],
                    machine=str(raw.get("machine") or self.hostname),
                    started_at=started_at,
                    ended_at=ended_at,
                    returncode=raw["returncode"] if type(raw.get("returncode")) is int else None,
                    status=status,
                    log_path=log_path,
                    meta_path=meta_path,
                    _log_loaded=False,
                )
                if was_running:
                    job.append_output(b"\n[pogo-fleet] interrupted when host app or bridge restarted\n")
                    job.save_meta()
                loaded.append(job)
            except (OSError, ValueError, TypeError, OverflowError):
                continue
        loaded.sort(key=lambda j: j.started_at)
        for job in loaded[-MAX_RECENT_JOBS:]:
            self._jobs[job.id] = job
            self._job_order.append(job.id)

    def _machine_context(self) -> tuple[str, dict[str, dict]]:
        try:
            machines = fleet_entrypoint.machine_configs()
            return fleet_entrypoint.local_machine(machines), machines
        except Exception:
            local = os.environ.get("POGO_MACHINE") or self.hostname or "local"
            return local, {local: {"hostnames": [self.hostname]}}

    def _configured_machines(self) -> list[dict[str, Any]]:
        local, machines = self._machine_context()
        result = []
        for name, cfg in machines.items():
            names = cfg.get("hostnames")
            result.append(
                {
                    "name": name,
                    "local": name == local,
                    "hostnames": [h for h in names if isinstance(h, str)] if isinstance(names, list) else [],
                    "has_ssh": bool(cfg.get("ssh_host")),
                }
            )
        return result

    def _scan_machines(self, path: Path) -> list[dict[str, Any]]:
        """Reuse only host setup. Always re-read device profiles, locks and live probes."""
        mode = os.environ.get("POGO_FLEET_TRANSPORT", "").strip().lower()
        key = None
        # In app transport mode machine_configs() also depends on live peer state.
        if mode != "app":
            with contextlib.suppress(OSError):
                st = path.stat()
                key = (path, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size,
                       mode, os.environ.get("POGO_MACHINE"), os.environ.get("PATH"))
        if self._machine_cache is not None and self._machine_cache[0] == key:
            return self._machine_cache[1]
        try:
            fleet_entrypoint.apply_local_environment()
        except Exception:
            key = None
        configured = self._configured_machines()
        self._machine_cache = (key, configured) if key is not None else None
        return configured

    def _initial_snapshot(self) -> dict[str, Any]:
        configured = self._configured_machines()
        return {
            "machine": next(m["name"] for m in configured if m["local"]),
            "hostname": self.hostname,
            "version": self.host_version,
            "port": self.port,
            "pid": os.getpid(),
            "project_dir": str(PROJECT_ROOT),
            "python": sys.executable,
            "config_dir": str(config_paths.private_config_dir()),
            "state_dir": str(config_paths.state_dir()),
            "configured_machines": configured,
            "adb_path": "",
            "adb_ready": False,
            "appium_ready": False,
            "appium_launcher": None,
            "devices": [],
            "probe_errors": [],
            "roles": _load_private_roles(),
            "ai_backends": throw_tuning.available_backends(),
            "updated_at": 0.0,
        }

    def start_scanner(self) -> None:
        if self._scanner_thread is not None and self._scanner_thread.is_alive():
            return
        self._scanner_thread = threading.Thread(
            target=self._scanner_loop,
            name="pogo-device-scanner",
            daemon=True,
        )
        self._scanner_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._scan_trigger.set()
        with self._lock:
            self._shutting_down = True
            jobs = [j for j in self._jobs.values() if j.process is not None and not j._finished.is_set()]
        for job in jobs:
            if job.status == "running":
                with contextlib.suppress(KeyError):
                    self.stop_job(job.id, force=False)
        # The readers and signal escalation run on daemon threads. Give them
        # one shared grace period to reap the workers and persist final logs.
        deadline = time.monotonic() + JOB_STOP_GRACE_SECONDS + 3.0
        for job in jobs:
            job._finished.wait(max(0.0, deadline - time.monotonic()))

    def has_active_work(self) -> bool:
        with self._lock:
            return bool(self._pending_starts or self._peer_workers) or any(
                j.status == "running" for j in self._jobs.values()
            )

    @contextlib.contextmanager
    def starting_work(self) -> Iterator[None]:
        """Keep an idle-only restart from racing a job or peer worker launch."""
        with self._lock:
            if self._shutting_down:
                raise RuntimeError("Host bridge is shutting down")
            self._pending_starts += 1
        try:
            yield
        finally:
            with self._lock:
                self._pending_starts -= 1

    def begin_shutdown(self, *, if_idle: bool, from_ui: bool = False) -> bool:
        with self._lock:
            if if_idle and self.has_active_work():
                return False
            # The UI's Quit & Stop prompt only lists jobs. A Mac doing work
            # for a peer can have none, in which case closing its UI should
            # wait for that work just as an unexpected UI exit does.
            if (from_ui and self._parent_pid > 1 and (self._peer_workers or self._pending_starts)
                    and not any(j.status == "running" for j in self._jobs.values())):
                self.detach_parent()
                return False
            self._shutting_down = True
            return True

    def attach_parent(self, parent_pid: int) -> dict[str, Any]:
        pid = int(parent_pid)
        if not 1 < pid <= 2**31 - 1:
            raise ValueError("parent_pid must identify a running app process")
        with self._lock:
            if self._shutting_down:
                raise RuntimeError("Host bridge is shutting down")
            self._parent_pid = pid
            self._detached = False
            self._idle_since = None
        return {"ok": True, "parent_pid": pid, "detached": False}

    def detach_parent(self) -> dict[str, Any]:
        with self._lock:
            self._parent_pid = 0
            self._detached = True
            self._idle_since = None
            active = self.has_active_work()
        return {"ok": True, "detached": True, "active_work": active}

    def should_auto_shutdown(self, now: float | None = None, idle_grace: float = 5.0) -> bool:
        ts = time.monotonic() if now is None else now
        with self._lock:
            active = self.has_active_work()
            if self._parent_pid > 1:
                try:
                    check_pid(self._parent_pid)
                    self._idle_since = None
                    return False
                except PermissionError:
                    self._idle_since = None
                    return False
                except ProcessLookupError:
                    if not active:
                        return True
                    # Parent UI exited while an automation is running — keep running detached until finished.
                    self._parent_pid = 0
                    self._detached = True
                    self._idle_since = None
                    return False
            if self._detached:
                if active:
                    self._idle_since = None
                    return False
                if self._idle_since is None:
                    self._idle_since = ts
                    return False
                return (ts - self._idle_since) >= idle_grace
            return False

    def _scanner_loop(self) -> None:
        while not self._stop_event.is_set():
            self._refresh_snapshot()
            self._scan_trigger.wait(timeout=self.scan_interval)
            self._scan_trigger.clear()

    def trigger_refresh(self) -> None:
        self._scan_trigger.set()

    def refresh_devices_now(self) -> dict[str, Any]:
        self._refresh_snapshot()
        return self.status_payload()

    def _refresh_snapshot(self) -> None:
        """Coalesce overlapping manual and automatic scans without blocking status reads."""
        with self._lock:
            pending = self._scan_in_progress
            if pending is None:
                completed = self._scan_in_progress = threading.Event()
        if pending is not None:
            pending.wait()
            return
        try:
            updated = self._scan_devices()
            with self._lock:
                self._snapshot = updated
        except Exception as exc:
            # In particular, never present stale cable ownership as a new scan.
            with self._lock:
                self._snapshot = {
                    **self._snapshot,
                    "devices": [],
                    "adb_ready": False,
                    "appium_ready": False,
                    "probe_errors": [f"scanner: {exc}"],
                    "updated_at": time.time(),
                }
        finally:
            with self._lock:
                self._scan_in_progress = None
                completed.set()

    def _scan_devices(self) -> dict[str, Any]:
        fleet_path = config_paths.default_config("pokemon-fleet.yaml")
        configured = self._scan_machines(fleet_path)
        machine = next(m["name"] for m in configured if m["local"])
        adb_binary = pokemon_fleet.default_adb_binary()
        adb_ready = bool(shutil.which(adb_binary) or Path(adb_binary).is_file())
        android = _start_probe("adb", lambda: _android_devices(machine, adb_binary, adb_ready))
        appium = _start_probe("appium", lambda: pokemon_fleet.appium_ready("http://127.0.0.1:4723"))
        snap = device_owners.local_snapshot(machine, platforms=("ios",))
        appium_launcher = pokemon_fleet.find_appium_launcher()
        adb_details, adb_errors = android.result()
        appium_is_ready = appium.result()

        devices: list[dict[str, Any]] = []
        registered_android: set[str] = set()
        errors = [*adb_errors, *snap.errors]
        if fleet_path.is_file():
            try:
                fleet = pokemon_fleet.load_fleet(fleet_path)
                for name, spec in sorted(fleet.devices.items()):
                    ident = spec.identifier
                    if spec.platform == "android":
                        registered_android.add(ident)
                        adb_state = adb_details.get(ident, {}).get("state")
                        connected = adb_state == "device"
                        conn_state = adb_state or "not_attached"
                        model = adb_details.get(ident, {}).get("model", "")
                    else:
                        connected = ident in snap.ios
                        conn_state = "attached" if connected else "not_attached"
                        model = "iPhone"
                    configured_machine = str(spec.config.get("machine") or "")
                    mismatched = bool(connected and configured_machine and configured_machine != machine)
                    busy, holder = _probe_device_lock(spec) if connected else (False, None)
                    op_readiness = {
                        op: pokemon_fleet.operation_readiness(spec, op)
                        for op in ("gifts", "gbl", "trade", "berries", "delete")
                    }
                    devices.append(
                        {
                            "name": name,
                            "platform": spec.platform,
                            "identifier": ident,
                            "enabled": spec.enabled,
                            "connected": connected,
                            "connection_state": conn_state,
                            "model": model,
                            "configured_machine": configured_machine,
                            "attached_machine": machine if connected else None,
                            "mismatched": mismatched,
                            "busy": busy,
                            "lock_holder": _short_lock_label(holder),
                            "unregistered": False,
                            "operations": op_readiness,
                        }
                    )
            except Exception as exc:
                errors.append(f"fleet config: {exc}")

        for serial, detail in sorted(adb_details.items()):
            if serial in registered_android:
                continue
            state = detail["state"]
            model = detail["model"]
            name = f"android:{serial}"
            spec = pokemon_fleet.DeviceSpec(name, "android", True, {"serial": serial}, fleet_path.parent)
            busy, holder = _probe_device_lock(spec) if state == "device" else (False, None)
            devices.append(
                {
                    "name": name,
                    "platform": "android",
                    "identifier": serial,
                    "enabled": True,
                    "connected": state == "device",
                    "connection_state": state,
                    "model": model,
                    "configured_machine": "",
                    "attached_machine": machine if state == "device" else None,
                    "mismatched": False,
                    "busy": busy,
                    "lock_holder": _short_lock_label(holder),
                    "unregistered": True,
                    "operations": {},
                }
            )

        return {
            "machine": machine,
            "hostname": self.hostname,
            "version": self.host_version,
            "port": self.port,
            "pid": os.getpid(),
            "project_dir": str(PROJECT_ROOT),
            "python": sys.executable,
            "config_dir": str(config_paths.private_config_dir()),
            "state_dir": str(config_paths.state_dir()),
            "configured_machines": configured,
            "adb_path": adb_binary,
            "adb_ready": adb_ready,
            "appium_ready": appium_is_ready,
            "appium_launcher": str(appium_launcher) if appium_launcher else None,
            "devices": devices,
            "probe_errors": errors,
            "roles": _load_private_roles(),
            "ai_backends": throw_tuning.available_backends(),
            "updated_at": time.time(),
        }

    def health_payload(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "service": "pogo-fleet",
                "machine": self._snapshot["machine"],
                "hostname": self.hostname,
                "version": self.host_version,
                "port": self.port,
                "token_hint": token_hint(self.token),
            }

    def status_payload(self) -> dict[str, Any]:
        with self._lock:
            payload = dict(self._snapshot)
            payload["port"] = self.port
            payload["jobs"] = [self._jobs[jid].to_dict() for jid in reversed(self._job_order)]
            payload["active_workers"] = [w.to_dict() for w in self._peer_workers.values()]
            payload["token_hint"] = token_hint(self.token)
            payload["known_peers"] = list(self._peers.keys())
            payload["ai_backend"] = self.ai_backend
        return payload

    def set_ai_backend(self, backend: str) -> dict[str, Any]:
        cleaned = backend.strip().lower()
        if cleaned not in throw_tuning.AI_BACKEND_TITLES:
            raise ValueError(f"Unknown AI backend: {backend!r}")
        with self._settings_lock:
            cfg = load_or_create_bridge_config(self.config_file)
            cfg["ai_backend"] = cleaned
            save_bridge_config(cfg, self.config_file)
            with self._lock:
                self.ai_backend = cleaned
        return {"ok": True, "ai_backend": cleaned}

    def update_peers(self, peers: dict[str, dict[str, Any]]) -> dict[str, Any]:
        cleaned: dict[str, dict[str, Any]] = {}
        for machine, info in peers.items():
            if not isinstance(machine, str) or not machine or not isinstance(info, dict):
                continue
            url = info.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            cleaned[machine] = {
                "url": url.rstrip("/"),
                "hostname": str(info.get("hostname") or ""),
                "token_file": str(self.config_file),
            }
        # A status poll and a job launch can post to /peers simultaneously.
        # Keep disk and memory in the same order, skipping unchanged publications.
        with self._peers_lock:
            path = active_peers_path()
            if self._peers_mtime is not None and self._peers == cleaned:
                with contextlib.suppress(FileNotFoundError):
                    if self._peers_mtime == path.stat().st_mtime_ns:
                        return {"ok": True, "peers": sorted(cleaned)}
            now = time.time()
            _write_private_json(path, {
                "updated_at": now,
                "bridge_pid": os.getpid(),
                "token_file": str(self.config_file),
                "peers": {name: {**info, "updated_at": now} for name, info in cleaned.items()},
            })
            with self._lock:
                self._peers = cleaned
                self._peers_mtime = path.stat().st_mtime_ns
        return {"ok": True, "peers": sorted(cleaned.keys())}

    def start_job(
        self,
        *,
        script: str,
        args: Sequence[str],
        title: str = "",
        scope: str = "app_fleet",
        target_devices: Sequence[str] = (),
        peers: dict[str, dict[str, Any]] | None = None,
    ) -> ManagedJob:
        if script not in ALLOWED_SCRIPTS:
            raise ValueError(f"Unsupported automation script: {script}")
        if scope not in {"app_fleet", "local", "ssh_fleet"}:
            raise ValueError(f"Unsupported fleet scope: {scope}")
        script_path = (PROJECT_ROOT / script).resolve()
        if not script_path.is_file():
            raise ValueError(f"Script not found in checkout: {script}")
        clean_args = [str(a) for a in args]
        if script == "research.py" and "--plan" in clean_args and "--claim-all" in clean_args:
            # The claim-all worker performs live claims even in plan mode.
            raise ValueError("Research --claim-all is a live action and cannot be combined with --plan")
        if scope == "local":
            if fleet_entrypoint.ALL_MACHINES_FLAG in clean_args:
                raise ValueError("Local scope cannot be combined with --allmachines")
            if script in LOCAL_WITHOUT_FLAG:
                clean_args = [arg for arg in clean_args if arg != "--local"]
            elif "--local" not in clean_args:
                clean_args.append("--local")
        if peers is not None:
            self.update_peers(peers)

        env = self.build_worker_env(include_tool_bins=True)
        machine = env["POGO_MACHINE"]
        env["POGO_FLEET_PEERS_FILE"] = str(active_peers_path())
        env["POGO_BRIDGE_CONFIG"] = str(self.config_file)
        env["POGO_AI_BACKEND"] = self.ai_backend
        if scope == "app_fleet":
            env["POGO_FLEET_TRANSPORT"] = "app"
        elif scope == "ssh_fleet":
            env["POGO_FLEET_TRANSPORT"] = "hybrid"
        else:
            env["POGO_FLEET_TRANSPORT"] = "local"

        module = ".".join(Path(script).with_suffix("").parts)
        cmd = [sys.executable, "-u", "-m", module, *clean_args]
        if os.name == "nt":
            cmd[1:1] = ["-X", "utf8", "-B"]

        job_id = uuid.uuid4().hex[:12]
        log_path = self.jobs_storage_dir / f"{job_id}.log"
        job = ManagedJob(
            id=job_id,
            title=title or f"{Path(script).stem} {' '.join(clean_args)}".strip(),
            script=script,
            args=clean_args,
            scope=scope,
            target_devices=list(target_devices),
            machine=machine,
            started_at=time.time(),
            log_path=log_path,
            meta_path=self.jobs_storage_dir / f"{job_id}.json",
        )
        header = f"$ python -m {module} {' '.join(clean_args)}\n"
        job.append_output(header.encode("utf-8"))

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                log_path.unlink()
            raise
        job.process = proc
        job.save_meta()

        with self._lock:
            self._jobs[job.id] = job
            self._job_order.append(job.id)
            self._prune_finished_jobs_locked()

        reader = threading.Thread(
            target=self._watch_job,
            args=(job,),
            name=f"pogo-job-{job.id}",
            daemon=True,
        )
        reader.start()
        self.trigger_refresh()
        return job

    def _prune_finished_jobs_locked(self) -> None:
        # A long-running oldest job must not pin every later log in memory.
        for job_id in self._job_order.copy():
            if len(self._job_order) <= MAX_RECENT_JOBS:
                break
            job = self._jobs[job_id]
            if job.status == "running":
                continue
            self._job_order.remove(job_id)
            del self._jobs[job_id]
            with job._lock:
                for path in (job.meta_path, job.log_path):
                    if path is not None:
                        with contextlib.suppress(OSError):
                            path.unlink()

    def _watch_job(self, job: ManagedJob) -> None:
        proc = job.process
        assert proc is not None and proc.stdout is not None
        try:
            while True:
                chunk = os.read(proc.stdout.fileno(), 8192)
                if not chunk:
                    break
                job.append_output(chunk)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                proc.stdout.close()
        code = proc.wait()
        # A client may stop polling as soon as it sees a terminal status.
        # Publish the exit code, footer and final byte count as one update.
        with job._lock:
            job.returncode = code
            job.ended_at = time.time()
            status = "stopped" if job.stop_requested else ("succeeded" if code == 0 else "failed")
            job.append_output(f"\n[pogo-fleet] finished ({status}, exit {code})\n".encode("utf-8"))
            job._close_log_locked()
            job.status = status
            job.save_meta()
            job._finished.set()
        with self._lock:
            self._prune_finished_jobs_locked()
        self.trigger_refresh()

    def get_job(self, job_id: str) -> ManagedJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def stop_job(self, job_id: str, *, force: bool = False) -> ManagedJob:
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"Unknown job: {job_id}")
        with job._lock:
            proc = job.process
            if proc is None or proc.poll() is not None or (job.stop_requested and not force):
                return job
            sig = signal.SIGKILL if force else signal.SIGINT
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                return job
            except OSError:
                proc.send_signal(sig)
            job.stop_requested = True
            job.append_output(f"\n[pogo-fleet] sending {sig.name}...\n".encode("utf-8"))
        if not force:
            def _escalate() -> None:
                try:
                    proc.wait(timeout=JOB_STOP_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    with job._lock:
                        if proc.poll() is None:
                            job.append_output(b"[pogo-fleet] still running; sending SIGTERM...\n")
                            with contextlib.suppress(OSError):
                                os.killpg(proc.pid, signal.SIGTERM)
            threading.Thread(target=_escalate, daemon=True).start()
        return job

    def register_peer_worker(self, origin: str, worker: Sequence[str], pid: int | None) -> str:
        wid = uuid.uuid4().hex[:10]
        summary = " ".join(worker[:5])
        with self._lock:
            self._peer_workers[wid] = ActivePeerWorker(
                id=wid,
                origin=origin,
                summary=summary,
                started_at=time.time(),
                pid=pid,
            )
        self.trigger_refresh()
        return wid

    def unregister_peer_worker(self, wid: str) -> None:
        with self._lock:
            self._peer_workers.pop(wid, None)
        self.trigger_refresh()

    def build_worker_env(self, *, include_tool_bins: bool = False) -> dict[str, str]:
        machine, machines = self._machine_context()
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["POGO_MACHINE"] = machine
        env["POGO_CONFIG_DIR"] = str(config_paths.private_config_dir())
        env["POGO_STATE_DIR"] = str(config_paths.state_dir())
        prefixes = machines.get(machine, {}).get("path_prefix", [])
        entries = []
        if isinstance(prefixes, list):
            entries.extend(str(config_paths.expand_user_path(v)) for v in prefixes if isinstance(v, str))
        if include_tool_bins:
            entries.extend([str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"])
        if entries:
            entries.extend(env.get("PATH", "").split(os.pathsep))
            env["PATH"] = os.pathsep.join(dict.fromkeys(e for e in entries if e))
        return env

    def list_session_logs(self) -> list[dict[str, Any]]:
        folder = config_paths.state_dir() / "logs"
        if not folder.is_dir():
            return []

        def entries() -> Iterator[dict[str, Any]]:
            for path in folder.glob("*.log"):
                try:
                    st = path.lstat()
                except OSError:
                    continue  # log rotated while we were listing it
                if stat.S_ISREG(st.st_mode):
                    yield {"name": path.name, "size": st.st_size, "modified": st.st_mtime}

        return heapq.nlargest(40, entries(), key=lambda item: (item["modified"], item["name"]))

    def read_session_log(self, filename: str, max_bytes: int = 128_000) -> str:
        if "/" in filename or "\\" in filename or "\0" in filename or not filename.endswith(".log"):
            raise ValueError("invalid log filename")
        path = config_paths.state_dir() / "logs" / filename
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(filename)
        data, start = _read_tail(path, max_bytes)
        prefix = "... (truncated to latest output)\n" if start else ""
        return prefix + data.decode("utf-8", errors="replace")


def _serve_upgraded_exec(conn: socket.socket, state: BridgeState) -> None:
    """Handle one authenticated `Upgrade: pogo-exec` streaming worker session."""
    send_lock = threading.Lock()

    def safe_send(frame_type: int, payload: bytes = b"") -> None:
        with send_lock:
            with contextlib.suppress(OSError):
                bridge_client.send_frame(conn, frame_type, payload)

    proc: subprocess.Popen[bytes] | None = None
    worker_id: str | None = None
    try:
        frame_type, payload = bridge_client.recv_frame(conn)
        if frame_type != bridge_client.FRAME_START:
            safe_send(bridge_client.FRAME_ERROR, json.dumps({"error": "expected START frame"}).encode("utf-8"))
            return
        meta = json.loads(payload.decode("utf-8"))
        worker = _sanitize_worker_argv(meta.get("worker"))
        origin = str(meta.get("origin") or "peer")[:64]

        cmd = [sys.executable, *worker]
        with state.starting_work():
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=state.build_worker_env(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            worker_id = state.register_peer_worker(origin, worker, proc.pid)

        def pump_out(stream: Any, frame_kind: int) -> None:
            try:
                fd = stream.fileno()
                while True:
                    chunk = os.read(fd, 32768)
                    if not chunk:
                        break
                    safe_send(frame_kind, chunk)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    stream.close()

        t_out = threading.Thread(target=pump_out, args=(proc.stdout, bridge_client.FRAME_STDOUT), daemon=True)
        t_err = threading.Thread(target=pump_out, args=(proc.stderr, bridge_client.FRAME_STDERR), daemon=True)
        t_out.start()
        t_err.start()

        def pump_in() -> None:
            assert proc is not None
            try:
                while True:
                    ftype, data = bridge_client.recv_frame(conn)
                    if ftype == bridge_client.FRAME_STDIN:
                        if proc.stdin is not None:
                            proc.stdin.write(data)
                            proc.stdin.flush()
                    elif ftype == bridge_client.FRAME_STDIN_EOF:
                        if proc.stdin is not None:
                            with contextlib.suppress(OSError):
                                proc.stdin.close()
                    elif ftype == bridge_client.FRAME_SIGNAL:
                        sig_name = json.loads(data.decode("utf-8")).get("sig", "SIGINT")
                        sig = signal.SIGTERM if sig_name == "SIGTERM" else signal.SIGINT
                        with contextlib.suppress(OSError):
                            os.killpg(proc.pid, sig)
            except (EOFError, OSError, ValueError):
                # Client dropped; terminate worker cleanly so locks release.
                if proc.poll() is None:
                    with contextlib.suppress(OSError):
                        os.killpg(proc.pid, signal.SIGINT)
                if proc.stdin is not None:
                    with contextlib.suppress(OSError):
                        proc.stdin.close()

        t_in = threading.Thread(target=pump_in, daemon=True)
        t_in.start()

        rc = proc.wait()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        safe_send(bridge_client.FRAME_EXIT, json.dumps({"returncode": rc}).encode("utf-8"))
    except Exception as exc:
        safe_send(bridge_client.FRAME_ERROR, json.dumps({"error": f"{type(exc).__name__}: {exc}"}).encode("utf-8"))
    finally:
        if worker_id is not None:
            state.unregister_peer_worker(worker_id)
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGINT)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)


class PoGOBridgeServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def server_bind(self) -> None:
        # HTTPServer's reverse DNS lookup can take longer than the app's
        # startup timeout. The bridge already has its advertised hostname.
        socketserver.TCPServer.server_bind(self)
        self.server_name = self.state.hostname
        self.server_port = self.server_address[1]

    def __init__(self, server_address: tuple[str, int], state: BridgeState, shutdown_cb: Any = None) -> None:
        self.state = state
        self.shutdown_cb = shutdown_cb
        super().__init__(server_address, PoGOBridgeHandler)


class PoGOBridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: PoGOBridgeServer

    def log_message(self, format: str, *args: Any) -> None:
        return  # quiet by default

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        provided = header[7:].strip()
        return hmac.compare_digest(provided.encode("utf-8"), self.server.state.token.encode("utf-8"))

    def _send_json(self, code: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.close_connection = True
        # A slow USB scan can outlive the caller's HTTP timeout.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.end_headers()
            self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("request body too large")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        state = self.server.state

        if path == "/v1/health":
            self._send_json(HTTPStatus.OK, state.health_payload())
            return

        if not self._authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return

        if path == "/v1/status":
            self._send_json(HTTPStatus.OK, state.status_payload())
            return

        if path.startswith("/v1/jobs/") and path.endswith("/log"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                job = state.get_job(parts[2])
                if job is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found"})
                    return
                query = parse_qs(parsed.query)
                try:
                    offset = max(0, int(query.get("offset", ["0"])[0]))
                except ValueError:
                    offset = 0
                self._send_json(HTTPStatus.OK, job.log_response(offset))
                return

        if path == "/v1/session-logs":
            self._send_json(HTTPStatus.OK, {"ok": True, "logs": state.list_session_logs()})
            return

        if path.startswith("/v1/session-logs/"):
            filename = unquote(path[len("/v1/session-logs/") :])
            try:
                content = state.read_session_log(filename)
            except FileNotFoundError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "log not found"})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "name": filename, "text": content})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        state = self.server.state

        if not self._authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "unauthorized"})
            return

        if path == "/v1/exec":
            upgrade = (self.headers.get("Upgrade") or "").strip().lower()
            if upgrade != "pogo-exec":
                self._send_json(HTTPStatus.UPGRADE_REQUIRED, {"ok": False, "error": "Upgrade: pogo-exec required"})
                return
            self.wfile.write(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Connection: Upgrade\r\n"
                b"Upgrade: pogo-exec\r\n"
                b"\r\n"
            )
            self.wfile.flush()
            self.close_connection = True
            _serve_upgraded_exec(self.connection, state)
            return

        try:
            body = self._read_json()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return

        if path == "/v1/refresh":
            sync = parse_qs(parsed.query).get("sync", ["1"])[0] != "0"
            if sync:
                self._send_json(HTTPStatus.OK, state.refresh_devices_now())
            else:
                state.trigger_refresh()
                self._send_json(HTTPStatus.OK, state.status_payload())
            return

        if path == "/v1/peers":
            peers = body.get("peers")
            if not isinstance(peers, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "peers must be an object"})
                return
            try:
                result = state.update_peers(peers)
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/v1/settings":
            backend = body.get("ai_backend")
            if not isinstance(backend, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "ai_backend must be a string"})
                return
            try:
                self._send_json(HTTPStatus.OK, state.set_ai_backend(backend))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        if path == "/v1/attach":
            try:
                pid = int(body.get("parent_pid") or 0)
            except (ValueError, TypeError, OverflowError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "parent_pid must be an integer"})
                return
            try:
                result = state.attach_parent(pid)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/v1/detach":
            self._send_json(HTTPStatus.OK, state.detach_parent())
            return

        if path == "/v1/shutdown":
            if_idle = body.get("if_idle", False)
            if not isinstance(if_idle, bool):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "if_idle must be a boolean"})
                return
            if not state.begin_shutdown(if_idle=if_idle, from_ui=True):
                if if_idle:
                    self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": "Jobs or peer workers are active"})
                else:
                    self._send_json(HTTPStatus.OK, {"ok": True, "shutting_down": False, "detached": True})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "shutting_down": True})
            cb = self.server.shutdown_cb
            if cb is not None:
                threading.Thread(target=cb, daemon=True).start()
            else:
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if path == "/v1/jobs":
            script = str(body.get("script") or "").strip()
            raw_args = body.get("args", [])
            if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "args must be a list of strings"})
                return
            title = str(body.get("title") or "")
            scope = str(body.get("scope", "app_fleet"))
            targets = body.get("target_devices", [])
            if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "target_devices must be a list of strings"})
                return
            peers = body.get("peers") if isinstance(body.get("peers"), dict) else None
            try:
                with state.starting_work():
                    job = state.start_job(
                        script=script,
                        args=raw_args,
                        title=title,
                        scope=scope,
                        target_devices=targets,
                        peers=peers,
                    )
            except (ValueError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "job": job.to_dict()})
            return

        if path.startswith("/v1/jobs/") and path.endswith("/stop"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                force = body.get("force", False)
                if not isinstance(force, bool):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "force must be a boolean"})
                    return
                try:
                    job = state.stop_job(parts[2], force=force)
                except KeyError:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found"})
                    return
                except OSError as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "job": job.to_dict()})
                return

        if path == "/v1/appium/start":
            try:
                pokemon_fleet.ensure_appium_server("http://127.0.0.1:4723", timeout=15.0)
                state.trigger_refresh()
                self._send_json(HTTPStatus.OK, {"ok": True, "appium_ready": True})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        if path == "/v1/appium/stop":
            try:
                pokemon_fleet.stop_idle_appium_server("http://127.0.0.1:4723", timeout=10.0)
                state.trigger_refresh()
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "appium_ready": pokemon_fleet.appium_ready("http://127.0.0.1:4723")},
                )
            except Exception as exc:
                self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})


def _watch_lifecycle(state: BridgeState, shutdown: Any) -> None:
    while not state._stop_event.wait(1.5):
        with state._lock:
            if not state.should_auto_shutdown():
                continue
            state.begin_shutdown(if_idle=True)
        shutdown()
        return


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the PoGO Fleet local/LAN host bridge.")
    parser.add_argument("--listen", default="0.0.0.0", help="Bind address (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=0, help=f"Bind port (default from fleet-bridge.json or {DEFAULT_PORT})")
    parser.add_argument("--parent-pid", type=int, default=0, help="Exit automatically when this PID exits and no jobs are running")
    parser.add_argument("--host-version", default="1.0.0", help="App version string reported by /v1/health")
    parser.add_argument("--config-file", type=Path, help="Override path to fleet-bridge.json")
    args = parser.parse_args(argv)

    try:
        cfg = load_or_create_bridge_config(args.config_file)
    except (OSError, ValueError) as exc:
        print(f"Unable to load fleet bridge settings: {exc}", file=sys.stderr, flush=True)
        return 1
    port = args.port or int(cfg.get("port") or DEFAULT_PORT)
    token = str(cfg["token"])

    if port != 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.25)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                print(f"Port {port} is already in use on this computer.", file=sys.stderr, flush=True)
                return 1

    state = BridgeState(
        token=token,
        port=port,
        host_version=args.host_version,
        config_file=args.config_file or bridge_config_path(),
        parent_pid=args.parent_pid,
    )
    server = PoGOBridgeServer((args.listen, port), state)
    actual_port = int(server.server_address[1])
    state.port = actual_port

    def request_shutdown(sig: int | None = None, _frame: Any = None) -> None:
        def finish() -> None:
            if sig is None or state.begin_shutdown(if_idle=False, from_ui=sig == signal.SIGINT):
                server.shutdown()

        threading.Thread(target=finish, daemon=True).start()

    server.shutdown_cb = request_shutdown
    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)

    threading.Thread(
        target=_watch_lifecycle,
        args=(state, request_shutdown),
        name="pogo-lifecycle-watch",
        daemon=True,
    ).start()

    state.start_scanner()
    print(f"PoGO Fleet bridge listening on {args.listen}:{actual_port}.", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        state.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
