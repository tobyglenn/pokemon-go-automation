"""Authenticated bidirectional exec client for PoGO Fleet peer bridges.

When `fleet_entrypoint.remote_shell_command()` targets a computer running the
PoGO Fleet macOS app, it spawns this module instead of `ssh`.  The client opens
a single HTTP/1.1 `Upgrade: pogo-exec` connection to the peer's local
`sources.host_bridge`, streams stdin/stdout/stderr using length-prefixed binary
frames, forwards SIGINT/SIGTERM to the remote worker, and exits with the remote
worker's exact return code. HTTPS peers use certificate-verified TLS. The
connection deadline ends once the upgrade and worker launch have been sent.

If the peer bridge cannot be reached, this client prints an unreachable marker
to stderr and exits 255 so existing fleet offline-host handling works identically
to SSH.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import math
import os
import select
import signal
import socket
import ssl
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit

FRAME_HEADER = struct.Struct("!BI")
FRAME_START = ord("S")
FRAME_STDIN = ord("I")
FRAME_STDIN_EOF = ord("E")
FRAME_SIGNAL = ord("G")
FRAME_STDOUT = ord("O")
FRAME_STDERR = ord("R")
FRAME_EXIT = ord("X")
FRAME_ERROR = ord("F")
MAX_FRAME_BYTES = 64 * 1024 * 1024  # large raw screenshots over remote_target


def send_frame(sock: socket.socket, frame_type: int, payload: bytes = b"") -> None:
    sock.sendall(FRAME_HEADER.pack(frame_type, len(payload)) + payload)


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise EOFError("peer connection closed")
        buf.extend(chunk)
    return bytes(buf)


def recv_frame(sock: socket.socket) -> tuple[int, bytes]:
    header = _recv_exact(sock, FRAME_HEADER.size)
    frame_type, length = FRAME_HEADER.unpack(header)
    if length > MAX_FRAME_BYTES:
        raise ValueError(f"frame too large: {length} bytes")
    payload = _recv_exact(sock, length) if length else b""
    return frame_type, payload


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("bridge connection deadline exceeded")
    return remaining


def _read_http_upgrade_response(sock: socket.socket, deadline: float) -> tuple[int, bytes]:
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        # A peer returning one byte at a time must not extend the handshake.
        sock.settimeout(_remaining_timeout(deadline))
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("connection closed before HTTP upgrade response")
        raw.extend(chunk)
        if len(raw) > 65536:
            raise ValueError("HTTP upgrade header too large")
    head, _, rest = bytes(raw).partition(b"\r\n\r\n")
    status_line, _, headers = head.partition(b"\r\n")
    parts = status_line.split(None, 2)
    if (len(parts) < 2 or parts[0] not in {b"HTTP/1.0", b"HTTP/1.1"}
            or len(parts[1]) != 3 or not parts[1].isdigit()):
        raise ValueError("invalid HTTP upgrade response")
    code = int(parts[1])
    if code == http.client.SWITCHING_PROTOCOLS:
        tokens: dict[bytes, set[bytes]] = {}
        for line in headers.split(b"\r\n"):
            key, _, value = line.partition(b":")
            tokens.setdefault(key.strip().lower(), set()).update(v.strip().lower() for v in value.split(b","))
        if b"upgrade" not in tokens.get(b"connection", ()) or b"pogo-exec" not in tokens.get(b"upgrade", ()):
            raise ValueError("peer did not switch to the pogo-exec protocol")
    return code, rest


class _BufferedSocket:
    """Wraps a socket with any leftover bytes read alongside the HTTP 101 header."""

    def __init__(self, sock: socket.socket, prefix: bytes = b"") -> None:
        self._sock = sock
        self._prefix = bytearray(prefix)

    def recv(self, size: int) -> bytes:
        if self._prefix:
            chunk = bytes(self._prefix[:size])
            del self._prefix[:size]
            return chunk
        return self._sock.recv(size)


def _load_token(token: str | None, token_file: str | None) -> str:
    if token:
        return token.strip()
    if token_file:
        path = Path(os.path.expanduser(token_file))
        data = json.loads(path.read_text(encoding="utf-8"))
        value = data.get("token") if isinstance(data, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    env_token = os.environ.get("POGO_BRIDGE_TOKEN", "").strip()
    if env_token:
        return env_token
    raise RuntimeError("No PoGO Fleet bridge token configured")


def run_remote(
    url: str,
    token: str,
    worker: Sequence[str],
    *,
    machine: str = "",
    connect_timeout: float = 10.0,
) -> int:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or "?" in url or "#" in url
                or not url.isprintable() or any(c.isspace() for c in url) or "\\" in url
                or parsed.port == 0):
            raise ValueError
        host = parsed.hostname.encode("idna").decode("ascii")
        port = parsed.port or (443 if parsed.scheme == "https" else 8795)
    except ValueError:
        # Invalid URLs can contain embedded credentials. Never echo them.
        print("invalid peer bridge URL, expected an HTTP or HTTPS host and port", file=sys.stderr, flush=True)
        return 1
    if not token or not token.isascii() or not token.isprintable() or token != token.strip():
        print("invalid peer bridge token", file=sys.stderr, flush=True)
        return 1
    if not math.isfinite(connect_timeout) or not 0 < connect_timeout <= threading.TIMEOUT_MAX:
        print("bridge timeout must be a positive finite number of seconds", file=sys.stderr, flush=True)
        return 1

    deadline = time.monotonic() + connect_timeout
    authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    raw_sock = None
    try:
        raw_sock = socket.create_connection((host, port), timeout=_remaining_timeout(deadline))
        with contextlib.suppress(OSError):
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if parsed.scheme == "https":
            context = ssl.create_default_context()
            raw_sock.settimeout(_remaining_timeout(deadline))
            raw_sock = context.wrap_socket(raw_sock, server_hostname=host)

        request = (
            f"POST /v1/exec HTTP/1.1\r\n"
            f"Host: {authority}\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"Connection: Upgrade\r\n"
            f"Upgrade: pogo-exec\r\n"
            f"Content-Length: 0\r\n"
            f"\r\n"
        ).encode("ascii")
        raw_sock.settimeout(_remaining_timeout(deadline))
        raw_sock.sendall(request)
        code, leftover = _read_http_upgrade_response(raw_sock, deadline)
        if code != http.client.SWITCHING_PROTOCOLS:
            msg = f"peer bridge rejected exec (HTTP {code})"
            if code in (401, 403):
                msg += " — check that both Macs share the same fleet token"
            print(msg, file=sys.stderr, flush=True)
            return 1 if code in (400, 401, 403) else 255

        start_payload = json.dumps(
            {
                "worker": list(worker),
                "machine": machine,
                "origin": os.environ.get("POGO_MACHINE") or socket.gethostname().split(".", 1)[0],
            }
        ).encode("utf-8")
        raw_sock.settimeout(_remaining_timeout(deadline))
        # From this point the command may already be running. A dropped stream
        # must not be treated as a machine that was offline before dispatch.
        try:
            send_frame(raw_sock, FRAME_START, start_payload)
            raw_sock.settimeout(None)
            return _stream_worker(raw_sock, leftover)
        except (EOFError, OSError, ValueError, TypeError, OverflowError) as exc:
            print(f"peer bridge stream failed after dispatch ({type(exc).__name__})", file=sys.stderr, flush=True)
            return 255
    except ssl.SSLError as exc:
        print(f"peer bridge TLS verification or handshake failed ({authority}): {exc}", file=sys.stderr, flush=True)
        return 1
    except ValueError as exc:
        print(f"peer bridge protocol error: {exc}", file=sys.stderr, flush=True)
        return 1
    except TimeoutError:
        print(f"connection timed out ({authority}) during bridge setup", file=sys.stderr, flush=True)
        return 255
    except (EOFError, OSError) as exc:
        print(f"connection refused or closed ({authority}): {exc}", file=sys.stderr, flush=True)
        return 255
    finally:
        if raw_sock is not None:
            with contextlib.suppress(OSError):
                raw_sock.close()


def _stream_worker(raw_sock: socket.socket, leftover: bytes) -> int:
    send_lock = threading.Lock()
    done = threading.Event()
    buffered = _BufferedSocket(raw_sock, leftover)

    def safe_send(frame_type: int, payload: bytes = b"") -> bool:
        with send_lock:
            try:
                send_frame(raw_sock, frame_type, payload)
                return True
            except OSError:
                return False

    def forward_signal(signum: int, _frame: object) -> None:
        sig_name = "SIGINT" if signum == signal.SIGINT else "SIGTERM"
        safe_send(FRAME_SIGNAL, json.dumps({"sig": sig_name}).encode("utf-8"))

    main_thread = threading.current_thread() is threading.main_thread()
    if main_thread:
        prev_int = signal.signal(signal.SIGINT, forward_signal)
        prev_term = signal.signal(signal.SIGTERM, forward_signal)

    try:
        def pump_stdin() -> None:
            try:
                stdin_fd = sys.stdin.fileno()
            except (AttributeError, OSError, ValueError):
                safe_send(FRAME_STDIN_EOF)
                return
            try:
                while not done.is_set():
                    ready, _, _ = select.select([stdin_fd], [], [], 0.25)
                    if done.is_set():
                        return
                    if not ready:
                        continue
                    chunk = os.read(stdin_fd, 65536)
                    if not chunk:
                        safe_send(FRAME_STDIN_EOF)
                        return
                    if not safe_send(FRAME_STDIN, chunk):
                        return
            except (OSError, ValueError):
                safe_send(FRAME_STDIN_EOF)

        stdin_thread = threading.Thread(target=pump_stdin, name="bridge-stdin", daemon=True)
        stdin_thread.start()

        stdout_buf = sys.stdout.buffer
        stderr_buf = sys.stderr.buffer
        while True:
            frame_type, payload = recv_frame(buffered)  # type: ignore[arg-type]
            if frame_type == FRAME_STDOUT:
                stdout_buf.write(payload)
                stdout_buf.flush()
            elif frame_type == FRAME_STDERR:
                stderr_buf.write(payload)
                stderr_buf.flush()
            elif frame_type in {FRAME_EXIT, FRAME_ERROR}:
                info = json.loads(payload.decode("utf-8"))
                if not isinstance(info, dict):
                    raise ValueError("invalid terminal frame")
                if frame_type == FRAME_EXIT:
                    return int(info.get("returncode", 1))
                print(info.get("error", "remote bridge error"), file=sys.stderr, flush=True)
                return 1
            else:
                raise ValueError("unrecognized frame type")
    finally:
        done.set()
        if main_thread:
            signal.signal(signal.SIGINT, prev_int)
            signal.signal(signal.SIGTERM, prev_term)


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if "--" in args_list:
        sep = args_list.index("--")
        own_args = args_list[:sep]
        worker_args = args_list[sep + 1 :]
    else:
        own_args = args_list
        worker_args = []

    parser = argparse.ArgumentParser(description="Stream a worker command through a PoGO Fleet peer bridge.")
    parser.add_argument("--url", required=True, help="Peer bridge base URL (e.g. http://host:8795)")
    parser.add_argument("--token", help="Bearer token")
    parser.add_argument("--token-file", help="Path to fleet-bridge.json holding the Bearer token")
    parser.add_argument("--machine", default="", help="Configured machine name of the peer")
    parser.add_argument("--timeout", type=float, default=10.0, help="Connect and bridge upgrade timeout in seconds")
    parsed = parser.parse_args(own_args)

    if not worker_args:
        print("bridge_client requires worker arguments after --", file=sys.stderr)
        return 2
    try:
        token = _load_token(parsed.token, parsed.token_file)
    except Exception as exc:
        print(f"bridge_client auth error: {exc}", file=sys.stderr)
        return 1
    return run_remote(
        parsed.url,
        token,
        worker_args,
        machine=parsed.machine,
        connect_timeout=parsed.timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
