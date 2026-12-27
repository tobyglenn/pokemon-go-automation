"""ADB plumbing shared by the Android workers.

Each worker used to carry its own copy of these helpers.  They live here once
so a fix (a foldable's second display, a config pulled into the wrong folder)
reaches every workflow.  Workers import the names into their own module, so
tests that patch `gift_android.find_display_id` and the like keep working.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import struct
import time
from pathlib import Path
from typing import Any, Callable, Collection, Iterable

import yaml

from . import config_paths


def adb_binary() -> str:
    """The adb this tree drives phones with, the same one the fleet layer asks.

    Two adb versions on one computer restart each other's server and drop every
    other run's connection, so the workers must not fall back to a different
    `adb` than `pokemon_fleet.default_adb_binary()` picks.
    """
    from . import pokemon_fleet

    return pokemon_fleet.default_adb_binary()


async def find_display_id(device: Any) -> str | None:
    """The display to capture, or None when the device only has one.

    Foldables report two displays, and `screencap` with no -d prints
    "[Warning] Multiple displays found, but no display id specified!" onto
    stdout ahead of the framebuffer, so the header unpack reads that text as the
    width and height and every screen read fails.

    The *active* display, not simply the first: folding the phone shut hands
    over to the cover display, which is a different size and coordinate space.
    """
    try:
        listed = await device.shell('dumpsys SurfaceFlinger --display-id')
        ids = re.findall(r'^Display (\d+)', listed, re.M)
        if len(ids) < 2:
            return None
        for viewport in (await device.shell('dumpsys display')).split('DisplayViewport{')[1:]:
            if 'isActive=true' not in viewport:
                continue
            match = re.search(r"uniqueId='local:(\d+)'", viewport)
            if match and match.group(1) in ids:
                return match.group(1)
        return ids[0]
    except Exception:
        return None


Frame = tuple[int, int, int, bytes]


# How long a killed adb client gets to be reaped.  When adb has to restart its
# server (Unity kills it), the forked server inherits the client's stdout
# pipe and keeps it open, and asyncio's Process.wait() waits for every pipe
# to close as well as for the exit: sample-receiver's gift leg hung there for good after
# "Screen read timed out" (24 Nov, server restarted 08:36:25).
REAP_TIMEOUT = 3.0


async def kill_and_reap(proc: Any, timeout: float = REAP_TIMEOUT) -> None:
    """Kill an adb client and wait for it, never longer than `timeout`."""
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    try:
        await asyncio.wait_for(proc.wait(), timeout)
    except asyncio.TimeoutError:
        # The child is gone; only a pipe held by the adb server keeps the
        # transport open.  Close it so no fd or waiter is left behind.
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()


async def capture_screen(
    device: Any,
    adb_binary: str,
    timeout: float,
    on_timeout: Callable[[], None] | None = None,
) -> bytes | None:
    """The raw stdout of `adb exec-out screencap`, or None if it could not be read.

    `adb exec-out screencap` wedges outright now and then: the device stays
    healthy and later reads work, but this one never returns.  It is killed
    after `timeout` seconds (SIGKILL: a wedged child is blocked in the transport
    read and ignores catchable signals) and `on_timeout` reports it.
    """
    args = [adb_binary, '-s', device.serial, 'exec-out', 'screencap']
    display_id = getattr(device, 'display_id', None)
    if display_id:
        args += ['-d', display_id]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        if on_timeout is not None:
            on_timeout()
        await kill_and_reap(proc)
        return None
    except OSError:
        return None
    return data


async def capture_screen_png(
    device: Any,
    adb_binary: str,
    timeout: float,
    on_timeout: Callable[[], None] | None = None,
) -> bytes | None:
    """The raw stdout of `adb exec-out screencap -p`, or None.

    The PNG of the same screen is about a tenth of the bytes the raw
    framebuffer takes, which is the whole point: see `capture_frame`.
    """
    args = [adb_binary, '-s', device.serial, 'exec-out', 'screencap', '-p']
    display_id = getattr(device, 'display_id', None)
    if display_id:
        args += ['-d', display_id]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        if on_timeout is not None:
            on_timeout()
        await kill_and_reap(proc)
        return None
    except OSError:
        return None
    return data


# The PNG signature, so a PNG cut off mid-transfer is told apart from a frame
# that simply did not arrive.
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'


def parse_png_framebuffer(data: bytes) -> Frame | None:
    """A PNG screen as (width, height, pixel_offset, data), or None.

    The frame this returns is the same shape the raw framebuffer parser
    returns -- RGBA bytes with a zero offset -- so everything downstream that
    reads pixels, offsets or bands works on either without knowing which
    capture produced it.
    """
    if not data.startswith(PNG_MAGIC):
        return None
    try:
        from PIL import Image
        import io

        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        return None
    if image.mode != 'RGBA':
        image = image.convert('RGBA')
    return image.width, image.height, 0, image.tobytes()


# Phones whose raw framebuffer does not survive the wire.  Kept per serial so
# one phone's sick link never slows another phone down.
_COMPRESSED_SCREENS: set[str] = set()

# A phone that has dropped off the bus needs a moment to come back, and the
# PNG read is retried while it does.  Both are bounded, so a phone that is
# gone for good does not spin.
PNG_ATTEMPTS = 3
PNG_RETRY_SECONDS = 1.0

# How long a phone keeps reading as PNG after its raw framebuffer failed.  The
# mark is a file, because every leg of a GBL day is a new process: a leg that
# starts with a raw read is a leg that takes the phone off the bus again, and
# the moto-g's day on 21 Dec 2026 ended that way -- one leg's raw read took
# the phone off the bus, the leg was ended by the watchdog, and the day was
# called over with the allowance unplayed.
PNG_MODE_DAYS = 7.0


def png_screen_dir() -> Path:
    """Where the per-phone PNG markers live."""
    return config_paths.state_dir() / 'screens'


def _png_marker(serial: str) -> Path:
    return png_screen_dir() / f"png-{serial}.txt"


def _reads_as_png(serial: str) -> bool:
    """Whether this phone's screens are read as PNGs."""
    if not serial:
        return False
    if serial in _COMPRESSED_SCREENS:
        return True
    marker = _png_marker(serial)
    try:
        age = (time.time() - marker.stat().st_mtime) / 86400.0
    except OSError:
        return False
    if age > PNG_MODE_DAYS:
        # The cable may have been changed; the raw read gets another try.
        try:
            marker.unlink()
        except OSError:
            pass
        return False
    return True


def _remember_png(serial: str) -> None:
    """Keep this phone's screens as PNGs, for the legs that come next."""
    if not serial:
        return
    _COMPRESSED_SCREENS.add(serial)
    try:
        png_screen_dir().mkdir(parents=True, exist_ok=True)
        _png_marker(serial).write_text(
            "the raw framebuffer does not survive this phone's USB link\n")
    except OSError:
        pass


def _forget_png(serial: str) -> None:
    _COMPRESSED_SCREENS.discard(serial)
    try:
        _png_marker(serial).unlink()
    except OSError:
        pass


def compressed_screens() -> frozenset[str]:
    """The phones currently read as PNG rather than as a raw framebuffer."""
    found = set(_COMPRESSED_SCREENS)
    try:
        for marker in png_screen_dir().glob("png-*.txt"):
            found.add(marker.stem.removeprefix("png-"))
    except OSError:
        pass
    return frozenset(found)


async def capture_frame(
    device: Any,
    adb_binary: str,
    timeout: float,
    on_timeout: Callable[[], None] | None = None,
    *,
    on_fallback: Callable[[], None] | None = None,
    recovery_seconds: float = 20.0,
) -> Frame | None:
    """One screen frame, from whichever transfer this phone's link can carry.

    The raw framebuffer is the fast path and what a healthy link wants.  It is
    also four and a half megabytes for a 720x1600 phone, and a marginal USB
    link cannot carry that: the transfer comes back short, the phone drops out
    of `adb devices`, and the next read fails too.  A phone in that state
    takes the same screen as a PNG instead -- about half a megabyte, which
    fits -- and keeps taking it for the rest of the run, because every failed
    raw read costs the phone another spell off the bus.  The mark is kept
    between runs as well, because every leg of a GBL day is a new process.

    The PNG path waits for a phone that has dropped off the bus to come back
    rather than failing on the first read: a truncated transfer leaves it
    gone for seconds, and a leg that gives up then has played nothing.

    `on_fallback` is called the first time a phone has to be read as a PNG,
    so a worker can say so in its log.
    """
    serial = str(getattr(device, 'serial', '') or '')
    if _reads_as_png(serial):
        frame = await capture_png_frame(
            device, adb_binary, timeout, recovery_seconds)
        if frame is not None:
            return frame
        # The compressed read failed, so the link may have recovered enough
        # for the raw one again.
        frame, _ = await _capture_raw_frame(device, adb_binary, timeout, on_timeout)
        if frame is not None:
            _forget_png(serial)
        return frame
    frame, truncated = await _capture_raw_frame(
        device, adb_binary, timeout, on_timeout)
    if frame is not None:
        return frame
    if on_fallback is not None:
        on_fallback()
    frame = await capture_png_frame(
        device, adb_binary, timeout, recovery_seconds)
    if frame is not None and truncated:
        # The phone sent a framebuffer that did not add up: its link cannot
        # carry one, and the next leg has to know that before it tries.
        _remember_png(serial)
    return frame


async def _capture_raw_frame(
    device: Any,
    adb_binary: str,
    timeout: float,
    on_timeout: Callable[[], None] | None = None,
) -> tuple[Frame | None, bool]:
    """The raw framebuffer, and whether the phone sent a short one.

    A phone that sent data that does not parse has a link that cannot carry
    the frame; a phone that sent nothing at all is simply not there.  Only
    the first is worth remembering.
    """
    data = await capture_screen(device, adb_binary, timeout, on_timeout)
    # Strictly parsed: a foldable with two displays prints a warning ahead of
    # the framebuffer when no display id is given, and that warning parses as
    # a width and height. The exact read rejects it, and the PNG below is
    # asked for with a display id.
    if data is None:
        return None, False
    frame = parse_framebuffer(data, exact=True)
    return frame, frame is None and bool(data)


async def capture_png_frame(
    device: Any,
    adb_binary: str,
    timeout: float,
    recovery_seconds: float = 20.0,
) -> Frame | None:
    """The screen as a PNG, waiting for a phone that has dropped off the bus."""
    from . import adb_resilience

    serial = str(getattr(device, 'serial', '') or '')
    deadline = time.monotonic() + recovery_seconds
    for attempt in range(1, PNG_ATTEMPTS + 1):
        data = await capture_screen_png(device, adb_binary, timeout)
        if data is not None:
            frame = parse_png_framebuffer(data)
            if frame is not None:
                return frame
        if attempt >= PNG_ATTEMPTS or time.monotonic() >= deadline:
            return None
        try:
            await adb_resilience.wait_for_phone(
                serial, min(deadline, time.monotonic() + 10))
        except Exception:
            # A phone that cannot be found is simply not back yet; the next
            # attempt is the one that has to work.
            pass
        await asyncio.sleep(PNG_RETRY_SECONDS)
    return None


def parse_framebuffer(data: bytes, *, exact: bool = False) -> Frame | None:
    """Split a screencap's stdout into (width, height, pixel_offset, data).

    Android 9+ appends a colorspace field, making the header 16 bytes rather
    than 12.  `exact` also demands the size match to the byte and RGBA_8888
    pixels, which rejects anything with junk prepended, such as the
    "[Warning] Multiple displays" line foldables print without a display id.
    """
    if len(data) < (16 if exact else 12):
        return None
    width, height, pixel_format = struct.unpack('<III', data[:12])
    size = width * height * 4
    if exact:
        for offset in (16, 12):
            if size + offset == len(data):
                break
        else:
            return None
        if pixel_format != 1:  # not RGBA_8888
            return None
        return width, height, offset, data
    offset = 16 if len(data) >= size + 16 else 12
    if len(data) < size + offset:
        return None
    return width, height, offset, data


async def swipe_tap(device: Any, point: list[int]) -> None:
    """A tap sent as a tiny 100 ms swipe, which the game registers more reliably."""
    x, y = point
    await device.shell(f'input swipe {x} {y} {x+1} {y+1} 100')


def _is_point(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(item, int) and not isinstance(item, bool) for item in value)
    )


def validate_config(
    config: Any,
    required: Collection[str],
    error: type[Exception],
    *,
    coordinate_keys: Iterable[str] | None = None,
) -> dict:
    """Check a parsed on-phone config, raising `error` rather than asserting.

    `assert` disappears under `python -O`, which let a malformed file through
    to the first tap.  `coordinate_keys` limits the [x, y] check to those keys;
    by default every value must be a point.
    """
    if not isinstance(config, dict):
        raise error('Incorrect config file format (should be an object with keys)')
    missing = set(required) - set(config)
    if missing:
        raise error(f'Missing config key(s): {missing}')
    keys = config.keys() if coordinate_keys is None else coordinate_keys
    for key in keys:
        if not _is_point(config[key]):
            raise error(f'Invalid coords format for {key} (should be a list of two integers)')
    return config


async def pull_config(
    device: Any,
    remote_path: str,
    tmp_name: str,
    required: Collection[str],
    error: type[Exception],
    *,
    coordinate_keys: Iterable[str] | None = None,
) -> dict:
    """Pull the phone's calibration file, parse and validate it, and set `device.config`.

    The copy lands in the private state directory under a per-device name, so
    concurrent pulls never share a file and nothing is written into the
    working directory.  `tmp_name` carries one `{}` for the device serial.
    """
    tmp_file_path = Path(config_paths.temporary_file(
        tmp_name.format(re.sub(r'\W', '_', device.serial))
    ))
    try:
        await device.pull(remote_path, tmp_file_path)
        content = tmp_file_path.read_text() if tmp_file_path.exists() else ''
    finally:
        tmp_file_path.unlink(missing_ok=True)
    if not content:
        raise error(f'Found no config file at {remote_path}')
    config = validate_config(
        yaml.safe_load(content), required, error, coordinate_keys=coordinate_keys
    )
    device.config = config
    return config
