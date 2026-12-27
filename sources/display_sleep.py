"""Put an idle fleet phone to sleep and verify its physical display state."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from . import file_lock as fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from . import config_paths, gbl_home_recovery, ios_wda_cleanup, pokemon_fleet

ROOT = Path(__file__).resolve().parent.parent
# A phone can drop off USB briefly (a call, a hub reset, an adb restart) while
# the run that just finished is putting its display to sleep. Keep a small
# background retry alive long enough to catch the reconnect instead of
# leaving the panel lit until somebody notices.
# Twelve hours: the Moto G came back on the bus after the old two-hour limit
# and stayed lit overnight (21 Dec 2026).
PENDING_RETRY_SECONDS = 12 * 60 * 60
PENDING_POLL_SECONDS = 15.0
PENDING_LOG_INTERVAL_SECONDS = 300.0



# While a run works, the screen may not time out between its taps, or the lock
# screen strands it (the razr, 21 Dec 2026).  A long timeout does that; the
# "stay awake while charging" setting must stay off, because a phone that
# falls off USB while still charging can then never go dark by itself, and no
# computer can reach it to switch it off (the Moto G, 21 Dec 2026).
WORK_TIMEOUT_MS = 60 * 60 * 1000
IDLE_TIMEOUT_MS = 10 * 60 * 1000


def screen_timeout_commands(milliseconds: int) -> list[tuple[str, ...]]:
    return [
        ("settings", "put", "global", "stay_on_while_plugged_in", "0"),
        ("settings", "put", "system", "screen_off_timeout", str(milliseconds)),
    ]


def release_awake(spec) -> None:
    """Back to an ordinary screen timeout; never a reason not to sleep the phone."""
    if spec.platform != "android":
        return
    for command in screen_timeout_commands(IDLE_TIMEOUT_MS):
        try:
            android(spec, *command)
        except Exception:
            pass


def android(spec, *args):
    return subprocess.check_output([pokemon_fleet.default_adb_binary(), "-s", spec.identifier, "shell", *args],
                                   text=True, timeout=15)


def screen_on(spec):
    if spec.platform == "ios":
        return ios_wda_cleanup.display_backlight(spec.identifier)
    power = android(spec, "dumpsys", "power")
    state = re.search(r"(?m)^\s*Display Power: state=(ON|OFF|DOZE(?:_SUSPEND)?)\b", power)
    if state:
        return state[1] != "OFF"
    wake = re.search(r"(?m)^\s*mWakefulness=(Awake|Asleep)\s*$", power)
    if wake:
        return wake[1] == "Awake"
    # Android can report Dozing after physically switching the built-in panel off.
    display = android(spec, "dumpsys", "display")
    panel = re.search(r"mBaseDisplayInfo=[^\n]*?\bdisplayId 0,[^\n]*?\bcommittedState (ON|OFF|DOZE(?:_SUSPEND)?)\b", display)
    return (panel[1] != "OFF") if panel else None


async def wait_until_off(spec):
    until = time.monotonic() + 20
    while await asyncio.to_thread(screen_on, spec) is not False:
        if time.monotonic() >= until:
            raise RuntimeError(f"{spec.name}: could not verify display off")
        await asyncio.sleep(1)


async def lock_display(spec, target):
    if spec.platform == "android":
        await asyncio.to_thread(android, spec, "input", "keyevent", "KEYCODE_SLEEP")
    else:
        driver = target.device.driver
        try:
            await asyncio.to_thread(driver.lock)
        except Exception as exc:
            if "timed out while waiting until the screen gets locked" not in str(exc).casefold():
                raise
            lit = await asyncio.to_thread(screen_on, spec)
            if lit is False:
                return
            if lit is not True or await asyncio.to_thread(driver.is_locked):
                raise
            # A single Consumer Power press locks newer iPhones when the
            # WDA lock request times out. Only press on a lit, unlocked device.
            await asyncio.to_thread(driver.execute_script, "mobile: performIoHidEvent",
                                    {"page": 12, "usage": 48, "durationSeconds": .005})


async def sleep_phone(spec):
    with pokemon_fleet.acquire_device_locks([spec]):
        await asyncio.to_thread(release_awake, spec)
        if await asyncio.to_thread(screen_on, spec) is not False:
            if spec.platform == "android":
                await lock_display(spec, None)
            else:
                target = await gbl_home_recovery.open_target(spec.name)
                try:
                    await lock_display(spec, target)
                finally:
                    await target.close()
        await wait_until_off(spec)


# --- Sleep retry after a temporary disconnect ---------------------------------------

def pending_dir() -> Path:
    return config_paths.state_dir() / "display-sleep" / "pending"


def pending_marker(spec) -> Path:
    return pending_dir() / f"{spec.name}.json"


@contextmanager
def _single_watcher(spec):
    """Only one background retry per phone; a duplicate launch exits quietly."""
    lock_path = pending_dir() / f"{spec.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        handle.close()


def clear_sleep_retry(spec) -> None:
    """A new run on this phone owns its display again until its own final step."""
    try:
        pending_marker(spec).unlink(missing_ok=True)
    except OSError:
        pass


def queue_sleep_retry(spec, reason: str = "") -> bool:
    """Remember that `spec` still needs its display off and start a detached retry.

    The retry only ever sleeps the phone; it never resumes or touches the game
    work that failed. Returns False if the request could not even be recorded,
    so callers can still report the original sleep error.
    """
    try:
        directory = pending_dir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        marker = pending_marker(spec)
        payload = {
            "name": spec.name,
            "platform": getattr(spec, "platform", ""),
            "identifier": getattr(spec, "identifier", ""),
            "reason": str(reason)[:500],
            "queued_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        temporary = marker.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(payload))
        temporary.replace(marker)
        log_path = config_paths.state_dir() / "logs" / "display-sleep-retry.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            subprocess.Popen(
                [sys.executable, "-u", "-m", "sources.display_sleep", spec.name],
                cwd=str(ROOT),
                env=dict(os.environ),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return True
    except Exception:
        return False


def _log(message: str) -> None:
    print(f"[display] {time.strftime('%H:%M:%S')} {message}", flush=True)


async def retry_sleep_until_reconnected(
    spec,
    *,
    timeout: float = PENDING_RETRY_SECONDS,
    poll: float = PENDING_POLL_SECONDS,
    log_interval: float = PENDING_LOG_INTERVAL_SECONDS,
) -> bool:
    """Wait for an offline phone, then put its display to sleep.

    Runs in its own detached process from `queue_sleep_retry`. Holds no device
    lock while the phone is absent, so another run that takes the phone first
    keeps it; once that run releases the phone, this retries and switches it
    off. Returns True once the display is verified off.
    """
    marker = pending_marker(spec)
    if not marker.exists():
        return False
    with _single_watcher(spec) as owner:
        if not owner:
            return False
        deadline = time.monotonic() + timeout
        last_log = 0.0
        last_reason = ""
        while time.monotonic() < deadline:
            if not marker.exists():
                return False
            try:
                if await asyncio.to_thread(screen_on, spec) is False:
                    marker.unlink(missing_ok=True)
                    _log(f"{spec.name}: display already off")
                    return True
                await sleep_phone(spec)
                marker.unlink(missing_ok=True)
                _log(f"{spec.name}: display verified off after reconnect")
                return True
            except Exception as exc:
                first_line = str(exc).splitlines()[0] if str(exc) else ""
                reason = f"{type(exc).__name__}: {first_line}"[:300]
                now = time.monotonic()
                if reason != last_reason or now - last_log >= log_interval:
                    _log(f"{spec.name}: waiting for {spec.platform} phone to reconnect ({reason})")
                    last_reason = reason
                    last_log = now
            await asyncio.sleep(poll)
        marker.unlink(missing_ok=True)
        _log(f"{spec.name}: gave up retrying display sleep after {timeout:.0f}s")
        return False


def main(arguments=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="fleet device whose display should be put to sleep again")
    parser.add_argument("--timeout", type=float, default=PENDING_RETRY_SECONDS,
                        help="seconds to wait for the phone to reconnect (default: %(default)s)")
    parser.add_argument("--poll", type=float, default=PENDING_POLL_SECONDS)
    args = parser.parse_args(arguments)
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    spec = fleet.devices.get(args.name)
    if spec is None:
        _log(f"{args.name}: unknown fleet device")
        return 2
    return 0 if asyncio.run(retry_sleep_until_reconnected(spec, timeout=args.timeout, poll=args.poll)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
