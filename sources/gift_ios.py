#!/usr/bin/env python3
"""Host-side Pokémon GO gift automation for a developer-enabled iPhone.

This is the iOS counterpart to gift.py.  Appium/WebDriverAgent replaces ADB,
but the open-loop step sequence and screenshot guard remain the same.  Button
coordinates are iOS logical points, not screenshot pixels.  For example, the
iPhone SE viewport is 375x667 points while screenshots are 750x1334.
"""

from __future__ import annotations

import argparse
from . import file_lock as fcntl
import io
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from PIL import Image
from selenium.webdriver.common.actions import interaction
from selenium.webdriver.common.actions.action_builder import ActionBuilder
from selenium.webdriver.common.actions.pointer_input import PointerInput

from . import goplus_schedule
from . import config_paths, gbl_vision, gift_android, gift_profile, gift_sort, ios_wda_cleanup, starter_ios_session

if TYPE_CHECKING:
    from appium import webdriver


DEFAULT_CONFIG = config_paths.default_config("ios-gifter.yaml")
ARTIFACT_ROOT = config_paths.state_dir()
DEFAULT_SCREENSHOT = ARTIFACT_ROOT / "gifts" / "ios-gifter-check.png"
OPEN_REFUSED_SCREENSHOT = ARTIFACT_ROOT / "gifts" / "ios-open-refused.png"


@dataclass(frozen=True)
class Step:
    name: str
    delay_after: float
    use_delay_modifier: bool = False


@dataclass(frozen=True)
class FriendRowChoice:
    point: list[int]
    open_allowed: bool
    notes: tuple[str, ...] = ()


GIFT_STEPS = (
    Step("OPEN_BTN", 3.0, True),
    Step("CLOSE_BTN", 2.0, True),
    Step("SEND_GIFT_BTN", 2.0, True),
    Step("FIRST_GIFT_BTN", 1.5),
    Step("SEND_BTN", 3.0, True),
    Step("FRIEND_CLOSE_BTN", 3.5, True),
    Step("SORT_BTN", 1.5),
    Step("CAN_RECEIVE_GIFT_BTN", 1.5),
    Step("SORT_BTN", 1.5),
    Step("CAN_RECEIVE_GIFT_BTN", 1.5),
    Step("NEXT_FRIEND_BTN", 2.0, True),
)

# The close that leaves a friend's screen for the friends list, as opposed to
# the one that dismisses a gift screen. It gets its own step name so the
# friend_close_scroll below can hang off it, and falls back to CLOSE_BTN, which
# is where the X sits on any phone whose friend screen fits in one viewport.
FALLBACK_KEYS = {"FRIEND_CLOSE_BTN": "CLOSE_BTN"}
GIFT_KEYS = ({step.name for step in GIFT_STEPS} - FALLBACK_KEYS.keys()) | {"GIFT_SORT_BTN"}
NEEDS_FRIENDS_LIST = {"SORT_BTN", "NEXT_FRIEND_BTN"}
NEEDS_FRIEND_SCREEN = {"OPEN_BTN"}

# The top header on Pokémon GO's friends list is bright and nearly greyscale.
GUARD_SAMPLE_X = (0.05, 0.95)
GUARD_SAMPLE_Y = (0.02, 0.07)
GUARD_SAMPLE_STEPS = 10
GUARD_MIN_BRIGHTNESS = 200
GUARD_MAX_SATURATION = 20
GUARD_RECOVER_ATTEMPTS = 3
GUARD_RECOVER_DELAY = 3
# Skip an isolated failed cycle, but stop after repeated failures.
GIFT_CYCLE_RETRIES = 3
# Repeated cycles with no outgoing or incoming gift can reopen the same friend.
IDLE_CYCLE_LIMIT = 3
# Cycles in a row that opened and sent nothing; no day allows more opens.
OPEN_ONLY_LIMIT = 20
# A flung profile keeps moving after the drag returns; tap before it settles
# and the close X is still travelling under the finger.
SCROLL_SETTLE = 1.5
# Let a recovered screen finish painting before sampling its controls.
SCREEN_SETTLE = 1.0
# A drag now and then does not register at all, which used to leave the close
# tap on the action row and open a trade lobby. friend_close_probe watches a
# spot the row occupies, so the scroll can be repeated until it is really clear.
CLOSE_SCROLL_ATTEMPTS = 3
# Seconds held still after the press and before the release, so the game sees a
# scroll starting rather than a tap landing.
DRAG_HOLD = 0.25
# How many looks a send gets to disable Send Gift before it counts as
# unconfirmed. Each look costs a screenshot plus the pause below.
SEND_CONFIRM_ATTEMPTS = 6
SEND_CONFIRM_PAUSE = 1
# Seconds to let a send's overlay clear before the close scroll starts.
PRE_SCROLL_SETTLE = 4
# Allow a daily-limit banner to clear before deciding whether CLOSE is safe.
OPEN_SETTLE_ATTEMPTS = 6
# Looks, a second apart, that SEND_BTN gets to light up after FIRST_GIFT. The
# picker can still be sliding in when the first look is taken, and one grey
# read used to end the phone's whole run as "no selectable outgoing gift".
SEND_READY_ATTEMPTS = 4
CLOSE_PROBE_MIN_BRIGHTNESS = 245
CLOSE_PROBE_MAX_SATURATION = 15
MAP_RECOVERY_KEYS = ("AVATAR_BTN", "FRIENDS_TAB_BTN")

# --- Choosing the row ---
# The iOS counterpart of the friends list read in gift_android.py, and the same
# two rules: a friend pinned above the sort by a remote trade waiting for an
# answer is stepped over, and a gift is only opened from a row drawn without
# the pale blue halo around the avatar. Sending is not affected by either --
# every friend who can receive a gift gets one while the bag holds any.
#
# Fractions of the screenshot, so the numbers do not care that iOS hands over
# 750x1334 pixels for a 375x667 point viewport. Measured on the SE's own
# friends list: rows are 239px on a 1334px screenshot, and the rules between
# them read 207-234 as a mean of the three channels.
ROW_RULE_X = (0.10, 0.70)  # of the width; clear of the dates and the avatars
ROW_RULE_LEVEL = (200, 240)
# The one number that had to move from the Android worker: iOS draws a softer
# rule, and the SE's measure 13 apart across the channels where the Android
# phones stay inside 12.
ROW_RULE_MAX_SPREAD = 16
ROW_RULE_WHITE_GAP = 12  # how far above a rule to test for the row's white
ROW_RULE_MIN_WHITE = 245
ROW_RULE_MIN_GAP = 20  # an anti-aliased rule covers more than one line
ROW_SCAN_TOP = 0.08  # below the ME/FRIENDS/SOCIAL header
ROW_MIN_HEIGHT = 0.08  # of the screenshot; the SE's rows are 0.18
# NEXT_FRIEND_BTN is configured on the first row, so a first row that lands
# anywhere else means the rules were misread. The whole read is then dropped
# and the configured point tapped exactly as before.
ROW_MATCH_TOLERANCE = 0.5  # of a row height

# The halo, sampled in the strips either side of the avatar. Both must glow: an
# avatar photo on a blue background fills the strip beside it on its own.
# The Android numbers came over unchanged and still separate cleanly on the SE
# -- haloed row 0.122 and 0.182, plain rows 0.000 and 0.016.
HALO_X = ((0.04, 0.09), (0.21, 0.26))
HALO_INSET = 0.1  # of the row height, off each end, to clear the rules
HALO_MIN_FRACTION = 0.05
# Which half of the list gifts are taken from; the halo is the cue, not the
# meaning. Flip it and gifts are opened from the haloed rows instead.
OPEN_FROM_HALOED_ROWS = False

# The countdown a row waiting on a remote trade carries where the other rows
# print a grey "Today"/"Yesterday". Orange there is the whole test. Measured
# 0.0000 on every row of the SE's list; the positive case has only been seen on
# Android, where a pinned Lucky Remote Trade row reads 0.033.
TRADE_TIMER_X = (0.70, 0.99)
TRADE_TIMER_Y = (0.03, 0.32)  # of the row height
TRADE_TIMER_MIN_FRACTION = 0.010


class GifterError(RuntimeError):
    pass


def acquire_direct_device_lock(udid: str):
    """Share the fleet lock when this worker is invoked outside its parent."""
    if os.environ.get("POKEMON_FLEET_LOCK_HELD") == "1":
        return None
    lock_dir = Path("/tmp/pokemon-go-fleet")
    lock_dir.mkdir(parents=True, exist_ok=True)
    handle = (lock_dir / f"{udid}.lock").open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise GifterError(
            f"Another automation session already owns iPhone {udid}; "
            "stopped before creating a second Appium session"
        ) from exc
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def release_direct_device_lock(handle) -> None:
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def load_config(path: Path) -> dict[str, Any]:
    try:
        config = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise GifterError(f"Config not found: {path}") from exc
    if not isinstance(config, dict):
        raise GifterError("Config root must be a YAML object")
    return config


def device_config(config: dict[str, Any]) -> dict[str, Any]:
    device = config.get("device")
    if not isinstance(device, dict):
        raise GifterError("Config needs a device object")
    for key in ("udid", "team_id", "wda_bundle_id"):
        if not isinstance(device.get(key), str) or not device[key].strip():
            raise GifterError(f"Config device.{key} must be set")
    return device


def coordinates(config: dict[str, Any]) -> dict[str, list[int]]:
    points = config.get("coordinates")
    if not isinstance(points, dict):
        raise GifterError("Config needs a coordinates object")
    missing = sorted(GIFT_KEYS - points.keys())
    if missing:
        raise GifterError(f"Missing coordinates: {', '.join(missing)}")
    for name, point in points.items():
        if (
            not isinstance(point, list)
            or len(point) != 2
            or not all(isinstance(value, int) for value in point)
        ):
            raise GifterError(f"{name} must be [x, y] integer logical points")
        if point == [0, 0]:
            raise GifterError(f"{name} is still the [0, 0] calibration placeholder")
    return points


def wda_startup_guidance(exc: Exception, name: str) -> GifterError | None:
    """Translate the common real-device trust failure into phone-side steps."""
    message = str(exc).lower()
    certificate_untrusted = (
        "developer app certificate is not trusted" in message
        or ("xcodebuild" in message and "code 65" in message)
    )
    if not certificate_untrusted:
        return None
    return GifterError(
        f"{name} would not launch WebDriverAgent. On the iPhone, open "
        "Settings > General > VPN & Device Management, open the Apple "
        "Development profile, and tap Trust. Keep the phone unlocked, then "
        "run gift.py again."
    )


def _connect_once(
    config: dict[str, Any], use_new_wda: bool = False
) -> "webdriver.Remote":
    try:
        from appium import webdriver
        from appium.options.ios import XCUITestOptions
    except ModuleNotFoundError as exc:
        raise GifterError(
            "Appium client is missing; install requirements-cross-platform.txt"
        ) from exc

    device = device_config(config)
    name = device.get("name", "iPhone")
    if (
        ios_wda_cleanup.display_backlight(device["udid"]) is False
        or ios_wda_cleanup.device_requires_unlock(device["udid"]) is True
    ):
        raise GifterError(
            f"{name} is locked or its screen is off. Wake and unlock the "
            "iPhone before starting automation; iOS will not launch "
            "WebDriverAgent while locked."
        )
    if not use_new_wda:
        # Reattaching to a warm WDA: see the note in gbl_ios.connect. A detached
        # one answers /status and then fails every tap.
        ios_wda_cleanup.clear_detached_wda(
            device["udid"],
            device.get("wda_local_port") or ios_wda_cleanup.WDA_DEFAULT_PORT,
        )
    capabilities = ios_wda_cleanup.xcuitest_capabilities(
        device, use_new_wda=use_new_wda, show_xcode_log=use_new_wda
    )
    server_url = config.get("server_url", "http://127.0.0.1:4723")
    try:
        return ios_wda_cleanup.start_session(
            lambda: webdriver.Remote(
                command_executor=server_url,
                options=XCUITestOptions().load_capabilities(capabilities),
            ),
            capabilities,
            udid=device["udid"],
            name=name,
        )
    except Exception as exc:
        if capabilities.get("appium:usePreinstalledWDA", False):
            raise GifterError(
                f"{name} could not launch the preinstalled WebDriverAgent. "
                "It was not rebuilt because rebuilding on a different Mac "
                "would replace its signing identity."
            ) from exc
        raise


def connect(
    config: dict[str, Any], use_new_wda: bool = False, retry: bool = True
) -> "webdriver.Remote":
    device = device_config(config)
    name = device.get("name", "iPhone")
    udid = device.get("udid", "")

    def open_driver():
        def create():
            return _connect_once(config, use_new_wda=use_new_wda)

        if not retry or not udid:
            return create()
        return ios_wda_cleanup.connect_with_retry(create, udid=udid, name=name, interval=45.0)

    try:
        return starter_ios_session.connect(
            udid, config.get("server_url", "http://127.0.0.1:4723"), open_driver
        )
    except Exception as exc:
        guidance = wda_startup_guidance(exc, name)
        if guidance is not None:
            raise guidance from exc
        raise


def close_driver(driver: webdriver.Remote) -> None:
    try:
        driver.quit()
    except Exception as exc:
        print(
            f"Warning: could not close iPhone gift automation session: {exc}",
            file=sys.stderr,
            flush=True,
        )
    else:
        print("iPhone gift worker disconnected", flush=True)


stale_wda_error = ios_wda_cleanup.stale_wda_error


def connect_ready(
    config: dict[str, Any],
) -> tuple[webdriver.Remote, dict[str, int]]:
    driver = connect(config)
    try:
        return driver, driver.get_window_rect()
    except Exception as exc:
        if not stale_wda_error(exc):
            close_driver(driver)
            raise

        print("iPhone target app is not active; activating Pokemon GO...", flush=True)
        try:
            driver.execute_script(
                "mobile: activateApp",
                {
                    "bundleId": device_config(config).get(
                        "bundle_id", "com.nianticlabs.pokemongo"
                    )
                },
            )
            return driver, driver.get_window_rect()
        except Exception as activation_exc:
            if not stale_wda_error(activation_exc):
                close_driver(driver)
                raise
            close_driver(driver)
            raise GifterError(
                "iPhone automation remained stale after activating Pokemon GO; "
                "stopped without reinstalling WebDriverAgent"
            ) from activation_exc


def tap(driver: webdriver.Remote, point: list[int]) -> None:
    driver.execute_script("mobile: tap", {"x": point[0], "y": point[1]})


def drag(driver: webdriver.Remote, path: list[int], duration: float = 0.5) -> None:
    """Scroll with a held, stepped gesture rather than one jump.

    "mobile: dragFromToForDuration" sends a single move, and the game's UI reads
    that as a click on whatever sits under the finger: dragging a friend profile
    with it opens a trade lobby instead of scrolling, which is how a cycle ends
    up stranded. Pressing, pausing, then moving in steps gives the scroll view
    the deltas it needs to claim the gesture. Measured on the iPhone SE: 12 of
    12 stepped drags scrolled cleanly, where the one-shot drag opened a lobby.
    """
    from_x, from_y, to_x, to_y = path
    steps = 8
    step_ms = max(1, int(duration * 1000 / steps))
    finger = PointerInput(interaction.POINTER_TOUCH, "finger")
    actions = ActionBuilder(driver, mouse=finger, duration=0)
    actions.pointer_action.move_to_location(from_x, from_y)
    actions.pointer_action.pointer_down()
    actions.pointer_action.pause(DRAG_HOLD)
    for step in range(1, steps + 1):
        actions.pointer_action.move_to_location(
            int(from_x + (to_x - from_x) * step / steps),
            int(from_y + (to_y - from_y) * step / steps),
        )
        actions.pointer_action.pause(step_ms / 1000)
    actions.pointer_action.pause(DRAG_HOLD)
    actions.pointer_action.pointer_up()
    actions.perform()


def friend_close_scroll(config: dict[str, Any]) -> list[int] | None:
    """Optional drag that clears a friend screen's X before the close.

    On a short viewport the friend screen's SEND GIFT / TRADE / BATTLE row
    scrolls over the close X, which is painted at a fixed screen point. The
    iPhone SE's viewport is 375x667 points and the profile needs about 740, so
    with the profile at the top the row sits across the X and the row wins the
    tap: measured there, the TRADE icon covers x 157-216, y 596-639 and
    CLOSE_BTN is [187, 630], dead centre of it, so the close opens a trade
    lobby. That is what leaves a cycle off the friends list before SORT_BTN.
    Scrolling the profile to its bottom moves the row off the X, which is
    still at the same CLOSE_BTN point, so no second coordinate is needed.

    Phones whose friend screen fits in one viewport leave this unset and tap
    the X where it already is.
    """
    value = config.get("friend_close_scroll")
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(isinstance(item, int) for item in value)
    ):
        raise GifterError(
            "friend_close_scroll must be [from_x, from_y, to_x, to_y] logical points"
        )
    return value


def friend_close_probe(config: dict[str, Any]) -> list[int] | None:
    """Optional point that reads blank once friend_close_scroll has landed.

    Put it on the part of the action row furthest from the X, so a registered
    scroll and a swallowed one read differently. On the SE the BATTLE icon at
    [303, 618] measures 134.6 brightness / 109.5 saturation with the profile at
    the top and 255.0 / 0.0 once it is scrolled to the bottom.
    """
    value = config.get("friend_close_probe")
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(item, int) for item in value)
    ):
        raise GifterError("friend_close_probe must be [x, y] logical points")
    return value


def screenshot_image(driver: webdriver.Remote) -> Image.Image:
    return Image.open(io.BytesIO(driver.get_screenshot_as_png())).convert("RGB")


def point_stats(
    driver: webdriver.Remote,
    point: list[int],
    logical_radius: int = 8,
) -> tuple[float, float]:
    """Mean brightness and RGB channel spread around a logical point."""
    image = screenshot_image(driver)
    rect = driver.get_window_rect()
    scale_x = image.width / rect["width"]
    scale_y = image.height / rect["height"]
    center_x = int(point[0] * scale_x)
    center_y = int(point[1] * scale_y)
    radius_x = max(1, int(logical_radius * scale_x))
    radius_y = max(1, int(logical_radius * scale_y))
    brightnesses: list[float] = []
    spreads: list[int] = []
    for y in range(center_y - radius_y, center_y + radius_y + 1, 4):
        for x in range(center_x - radius_x, center_x + radius_x + 1, 4):
            r, g, b = image.getpixel((x, y))
            brightnesses.append((r + g + b) / 3)
            spreads.append(max(r, g, b) - min(r, g, b))
    return sum(brightnesses) / len(brightnesses), sum(spreads) / len(spreads)


def point_saturation(
    driver: webdriver.Remote,
    point: list[int],
    logical_radius: int = 8,
) -> float:
    """Colored buttons score high; a blank stretch of the sheet scores near zero."""
    return point_stats(driver, point, logical_radius)[1]


def sort_direction(driver: webdriver.Remote, sort_point: list[int]) -> str | None:
    """Which way the friends list is sorted; None when unreadable."""
    try:
        image = screenshot_image(driver)
        scale = image.width / driver.get_window_rect()["width"]
    except Exception:  # a missed read only means the sort is tapped as configured
        return None
    return gift_sort.sort_arrow_image(image, [int(sort_point[0] * scale), int(sort_point[1] * scale)])


def send_gift_point(driver: webdriver.Remote) -> list[int] | None:
    """The lit SEND GIFT icon on a friend's profile, in logical points.

    None when it is greyed out (the friend cannot receive) or not on screen.
    Found rather than read at SEND_GIFT_BTN because the profile's action row
    moves with the friend after the remote-trade update.
    """
    image = screenshot_image(driver)
    found = gift_profile.find_send_gift_image(image)
    if found is None:
        return None
    rect = driver.get_window_rect()
    return [
        round(found[0] * rect["width"] / image.width),
        round(found[1] * rect["height"] / image.height),
    ]


def colored_action_available(driver: webdriver.Remote, point: list[int]) -> bool:
    return point_saturation(driver, point) >= 35


def is_friends_list(driver: webdriver.Remote) -> bool:
    image = screenshot_image(driver)
    width, height = image.size
    x0, x1 = GUARD_SAMPLE_X
    y0, y1 = GUARD_SAMPLE_Y
    last = GUARD_SAMPLE_STEPS - 1
    brightness = 0.0
    saturation = 0.0
    for yi in range(GUARD_SAMPLE_STEPS):
        y = int(height * (y0 + (y1 - y0) * yi / last))
        for xi in range(GUARD_SAMPLE_STEPS):
            x = int(width * (x0 + (x1 - x0) * xi / last))
            r, g, b = image.getpixel((x, y))
            brightness += (r + g + b) / 3
            saturation += max(r, g, b) - min(r, g, b)
    count = GUARD_SAMPLE_STEPS**2
    return brightness / count >= GUARD_MIN_BRIGHTNESS and saturation / count <= GUARD_MAX_SATURATION


def _row_rule(image: Image.Image, y: int) -> bool:
    """True if line `y` is one of the pale rules between friends list rows."""
    width = image.width
    x0, x1 = (int(width * f) for f in ROW_RULE_X)
    low, high = ROW_RULE_LEVEL
    total = count = 0
    for x in range(x0, x1, 8):
        red, green, blue = image.getpixel((x, y))
        if max(red, green, blue) - min(red, green, blue) > ROW_RULE_MAX_SPREAD:
            return False
        total += (red + green + blue) / 3
        count += 1
    if not count or not low <= total / count <= high:
        return False
    # The rule is the *bottom* of a row, and what sits above it is that row's
    # white background. Without this the tab underline and any pale band in an
    # avatar would be read as rules.
    above = max(y - ROW_RULE_WHITE_GAP, 0)
    total = count = 0
    for x in range(x0, x1, 8):
        red, green, blue = image.getpixel((x, above))
        total += (red + green + blue) / 3
        count += 1
    return bool(count) and total / count > ROW_RULE_MIN_WHITE


def friend_rows(image: Image.Image) -> list[tuple[int, int]]:
    """The top and bottom line of each whole friend row, top of the list first."""
    height = image.height
    rules: list[int] = []
    for y in range(int(height * ROW_SCAN_TOP), height):
        if rules and y - rules[-1] < ROW_RULE_MIN_GAP:
            continue
        if _row_rule(image, y):
            rules.append(y)
    least = int(height * ROW_MIN_HEIGHT)
    return [(a, b) for a, b in zip(rules, rules[1:]) if b - a >= least]


def _band_fraction(image: Image.Image, x_range, y_range, test) -> float:
    """How much of a box matches `test`, as a fraction of the pixels sampled."""
    x0, x1 = (int(image.width * f) for f in x_range)
    matched = total = 0
    for y in range(*y_range, 2):
        for x in range(x0, x1, 2):
            total += 1
            matched += test(*image.getpixel((x, y)))
    return matched / total if total else 0.0


def _halo_pixel(red: int, green: int, blue: int) -> bool:
    """The pale blue of the glow around a highlighted friend's avatar."""
    return blue >= 200 and blue - red >= 18 and abs(green - blue) <= 30 and red >= 140


def _trade_orange(red: int, green: int, blue: int) -> bool:
    """The orange the game prints a remote trade's countdown in."""
    return red >= 200 and 80 <= green <= 200 and blue <= 130 and red - blue >= 90


def row_is_highlighted(image: Image.Image, row: tuple[int, int]) -> bool:
    """True when the friend's avatar is ringed by the pale blue halo."""
    top, bottom = row
    inset = int((bottom - top) * HALO_INSET)
    band = (top + inset, bottom - inset)
    return min(
        _band_fraction(image, strip, band, _halo_pixel) for strip in HALO_X
    ) >= HALO_MIN_FRACTION


def row_waits_on_a_trade(image: Image.Image, row: tuple[int, int]) -> bool:
    """True for a row pinned above the sort by a remote trade in flight."""
    top, bottom = row
    height = bottom - top
    band = (top + int(height * TRADE_TIMER_Y[0]), top + int(height * TRADE_TIMER_Y[1]))
    return _band_fraction(image, TRADE_TIMER_X, band, _trade_orange) >= TRADE_TIMER_MIN_FRACTION


def choose_friend_row(
    image: Image.Image, point: list[int], scale_y: float
) -> FriendRowChoice:
    """Which row NEXT_FRIEND_BTN should open, and whether to open its gift.

    `point` is in logical points and `scale_y` converts those to screenshot
    pixels, which is the only real difference from the Android reader. Falls
    back to the configured point -- the behaviour before any of this -- whenever
    the list does not read the way it should.
    """
    rows = friend_rows(image)
    if not rows:
        return FriendRowChoice(point, True)
    top, bottom = rows[0]
    wanted = point[1] * scale_y
    if abs((top + bottom) / 2 - wanted) > (bottom - top) * ROW_MATCH_TOLERANCE:
        return FriendRowChoice(
            point,
            True,
            (
                "The list did not read as rows under NEXT_FRIEND_BTN; "
                "tapping the configured point",
            ),
        )
    notes: list[str] = []
    for row in rows:
        if row_waits_on_a_trade(image, row):
            notes.append("Stepping over a row waiting on a remote trade")
            continue
        highlighted = row_is_highlighted(image, row)
        open_allowed = highlighted == OPEN_FROM_HALOED_ROWS
        if not open_allowed:
            notes.append(
                "Leaving this friend's gift: their row is "
                + ("highlighted" if highlighted else "plain")
            )
        middle = int((row[0] + row[1]) / 2 / scale_y)
        return FriendRowChoice([point[0], middle], open_allowed, tuple(notes))
    # Every row on screen is waiting on a trade, which is a screen this cannot
    # read rather than a row to invent below the fold.
    notes.append("Every visible row is waiting on a trade; tapping the top one")
    return FriendRowChoice(point, True, tuple(notes))


def wait_for_screen_state(
    driver: webdriver.Remote,
    want_list: bool,
    timeout: float = 6,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_friends_list(driver) == want_list:
            time.sleep(SCREEN_SETTLE)
            return True
        time.sleep(1)
    return False


def wait_for_send_confirmation(driver: webdriver.Remote, point: list[int]) -> bool:
    """Poll until Send Gift goes inactive, which is what confirms the send.

    The "Gift sent!" toast can still be up when the step delay expires, and a
    single sample taken then reads the control as active and fails a send that
    actually went through.
    """
    for attempt in range(SEND_CONFIRM_ATTEMPTS):
        if not colored_action_available(driver, point):
            return True
        if attempt + 1 < SEND_CONFIRM_ATTEMPTS:
            time.sleep(SEND_CONFIRM_PAUSE)
    return False


def wait_for_send_completion(driver: webdriver.Remote, point: list[int]) -> bool:
    """Wait for stronger confirmation that sending completed."""
    deadline = time.monotonic() + (SEND_CONFIRM_ATTEMPTS * SEND_CONFIRM_PAUSE)
    while time.monotonic() < deadline:
        if wait_for_send_confirmation(driver, point):
            if _debug_send_flow():
                print(" Send confirmation path: Send button deactivated", flush=True)
            return True
        time.sleep(SEND_CONFIRM_PAUSE)
    return False


def _debug_send_flow() -> bool:
    return os.environ.get("GIFT_IOS_FLOW_DEBUG", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def close_button_clear(driver: webdriver.Remote, probe: list[int]) -> bool:
    brightness, saturation = point_stats(driver, probe)
    return (
        brightness >= CLOSE_PROBE_MIN_BRIGHTNESS
        and saturation <= CLOSE_PROBE_MAX_SATURATION
    )


def scroll_to_close(
    driver: webdriver.Remote,
    scroll: list[int],
    probe: list[int] | None,
) -> bool:
    """Drag the friend profile until its action row is off the close X.

    WDA drops a gesture now and then, and a dropped one used to be invisible:
    the close tap went to the row underneath and opened a trade lobby. With a
    probe configured the drag is repeated until the spot actually reads blank.
    """
    # A send leaves an overlay up for a few seconds, and a drag under it is not
    # treated as a scroll: it reaches the action row and opens a trade lobby.
    time.sleep(PRE_SCROLL_SETTLE)
    for attempt in range(1, CLOSE_SCROLL_ATTEMPTS + 1):
        drag(driver, scroll)
        time.sleep(SCROLL_SETTLE)
        if probe is None:
            return True
        if close_button_clear(driver, probe):
            if attempt > 1:
                print(f"  scroll registered on attempt {attempt}", flush=True)
            return True
    print("  friend screen would not scroll clear of its close button", flush=True)
    return False


def ensure_screen(
    driver: webdriver.Remote,
    points: dict[str, list[int]],
    step_name: str,
    scroll: list[int] | None = None,
    probe: list[int] | None = None,
) -> None:
    want_list = step_name in NEEDS_FRIENDS_LIST
    if is_friends_list(driver) == want_list:
        return
    recovery_key = "CLOSE_BTN" if want_list else "NEXT_FRIEND_BTN"
    expected = "friends list" if want_list else "friend screen"
    print(f"Not on {expected} before {step_name}; attempting recovery")
    for attempt in range(1, GUARD_RECOVER_ATTEMPTS + 1):
        if want_list and scroll is not None:
            # The stranded screen is usually a friend profile whose action row
            # is still over the close X, which is how the cycle got here: that
            # tap lands on TRADE. Repeat the scroll so the recovery tap cannot
            # make the same mistake the failed close did.
            scroll_to_close(driver, scroll, probe)
        tap(driver, points[recovery_key])
        if wait_for_screen_state(driver, want_list):
            print(f"Recovered after {attempt} tap(s)")
            return
    if want_list and all(key in points for key in MAP_RECOVERY_KEYS):
        print("Close recovery did not find the list; trying Map → Avatar → Friends")
        tap(driver, points["AVATAR_BTN"])
        time.sleep(GUARD_RECOVER_DELAY)
        tap(driver, points["FRIENDS_TAB_BTN"])
        if wait_for_screen_state(driver, True):
            print("Recovered from the map")
            return
    raise GifterError(
        f"Could not reach the {expected} before {step_name}; stopped instead of tapping blind"
    )


def run_gifts(
    driver: webdriver.Remote,
    config: dict[str, Any],
    count: int,
    guard: bool,
    dry_run: bool,
    all_mode: bool = False,
) -> int:
    points = coordinates(config)
    scroll = friend_close_scroll(config)
    probe = friend_close_probe(config)
    delay_modifier = float(config.get("delay_modifier", 0))

    completed = 0
    idle_cycles = 0
    outgoing_available = True

    for gift_number in range(1, count + 1):
        label = str(gift_number) if all_mode else f"{gift_number}/{count}"
        print(f"Gift {label}", flush=True)

        opened = False
        sent = False
        skip_send = False
        sorted_down = False

        for step in GIFT_STEPS:
            point_name = step.name
            # The game remembers the sort direction, so the second SORT +
            # CAN RECEIVE pair is only for when the first left it pointing up
            # The sort arrow shows the current direction.
            if sorted_down and step.name in ("SORT_BTN", "CAN_RECEIVE_GIFT_BTN"):
                continue
            if point_name not in points:
                point_name = FALLBACK_KEYS.get(point_name, point_name)

            if all_mode and not outgoing_available and step.name == "CAN_RECEIVE_GIFT_BTN":
                point_name = "GIFT_SORT_BTN"

            if (
                guard
                and not dry_run
                and step.name in NEEDS_FRIENDS_LIST | NEEDS_FRIEND_SCREEN
            ):
                ensure_screen(driver, points, step.name, scroll, probe)

            if all_mode and not dry_run and step.name == "OPEN_BTN" and open_with_stamp(driver, points):
                opened = True
                delay = step.delay_after + (delay_modifier if step.use_delay_modifier else 0)
                time.sleep(max(delay, 0))
                continue

            if all_mode and not dry_run and step.name == "OPEN_BTN":
                # Gift screen only exists if friend actually has incoming gift.
                opened = (
                    colored_action_available(driver, points[step.name])
                    and not friendship_heading_visible(driver)
                    and open_button_visible(driver, points[step.name])
                )
                if not opened:
                    print("  No incoming gift on friend; continuing Send Gift", flush=True)
                    continue

            if all_mode and not dry_run and step.name == "CLOSE_BTN" and not opened:
                print("  No gift screen dismiss; skipping close", flush=True)
                continue

            found_gift_point = None
            if all_mode and not dry_run and step.name == "SEND_GIFT_BTN":
                found_gift_point = send_gift_point(driver)
                if found_gift_point is None:
                    outgoing_available = False
                    skip_send = True

            if all_mode and step.name == "FIRST_GIFT_BTN" and skip_send:
                continue

            if scroll is not None and all_mode and not dry_run and step.name == "FRIEND_CLOSE_BTN":
                print(f"  scrolling the friend screen clear of its close button: {scroll}", flush=True)
                if not scroll_to_close(driver, scroll, probe):
                    # Tapping now would hit action row and open trade lobby; guard cannot recover.
                    raise GifterError(
                        "Friend screen did not scroll clear close button; "
                        "stopped instead of tapping the action row"
                    )

            if step.name == "SEND_BTN" and not dry_run:
                if skip_send:
                    print(
                        "  Skipping Send action for this friend due prior unconfirmed send",
                        flush=True,
                    )
                else:
                    send_btn_active = colored_action_available(driver, points[step.name])
                    if not send_btn_active:
                        print(
                            "  Send button is not visibly active; attempting send anyway",
                            flush=True,
                        )

                    x, y = points["SEND_BTN"]
                    print(f"  SEND_BTN: ({x}, {y})", flush=True)

                    if _debug_send_flow():
                        send_btn_saturation = point_saturation(driver, points[step.name])
                        send_gift_saturation = point_saturation(
                            driver, points["SEND_GIFT_BTN"]
                        )
                        print(
                            f" Send BTN pre: sat={send_btn_saturation:.1f}, "
                            f"send-GIFT sat={send_gift_saturation:.1f}",
                            flush=True,
                        )

                    tap(driver, points[step.name])
                    send_confirmed = wait_for_send_completion(driver, points["SEND_BTN"])

                    if not send_confirmed:
                        if _debug_send_flow():
                            send_btn_saturation = point_saturation(driver, points[step.name])
                            send_gift_saturation = point_saturation(
                                driver, points["SEND_GIFT_BTN"]
                            )
                            print(
                                f" Send BTN post: sat={send_btn_saturation:.1f}, "
                                f"send-GIFT sat={send_gift_saturation:.1f}",
                                flush=True,
                            )

                        if _debug_send_flow():
                            print(
                                " Send confirmation did not arrive; retrying SEND_BTN once",
                                flush=True,
                            )

                        # Retry one light-touch tap on SEND_BTN.
                        tap(driver, points["SEND_BTN"])
                        send_confirmed = wait_for_send_completion(
                            driver, points["SEND_BTN"]
                        )

                    if send_confirmed:
                        sent = True
                    elif all_mode:
                        print(
                            "  Send action still not confirmed; continuing as non-fatal",
                            flush=True,
                        )
                        skip_send = True
                    else:
                        raise GifterError(
                            "Gift send was not confirmed; Send Gift is still active. "
                            "Stopped before reporting a false success."
                        )

                delay = step.delay_after + (delay_modifier if step.use_delay_modifier else 0)
                time.sleep(max(delay, 0))
                continue

            x, y = found_gift_point or points[point_name]
            print(f"  {point_name}: ({x}, {y})", flush=True)
            if not dry_run:
                tap(driver, [x, y])

            if step.name == "SEND_GIFT_BTN":
                # Give gift grid one frame to appear before first gift tap.
                time.sleep(0.1)

            delay = step.delay_after + (delay_modifier if step.use_delay_modifier else 0)
            time.sleep(max(delay, 0))

            if point_name == "CAN_RECEIVE_GIFT_BTN" and not dry_run and "SORT_BTN" in points:
                direction = sort_direction(driver, points["SORT_BTN"])
                if direction == "down":
                    sorted_down = True
                elif direction is None:
                    print("  Sort direction not readable; tapping the sort as configured", flush=True)

        if opened or sent:
            idle_cycles = 0
            completed += 1
        else:
            idle_cycles += 1
            print(f"  No action completed ({idle_cycles}/15 idle cycles)", flush=True)
            if idle_cycles >= 15:
                print("  Stopping after 15 idle cycles", flush=True)
                return completed

        if not outgoing_available:
            print("  Stopping: no selectable outgoing gift remains", flush=True)
            return completed

    return completed

def friendship_heading_visible(driver: webdriver.Remote) -> bool:
    """True when FRIENDSHIP LEVEL is on screen: only a friend's profile has it.

    Read the whole frame because a cropped region can miss the small heading.
    """
    try:
        image = screenshot_image(driver)
        if not isinstance(image, Image.Image):
            return False
        boxes = gbl_vision.recognize(image)
        return any("friendship" in label for label in gbl_vision.labels(boxes, 0.4))
    except Exception as exc:
        print(f"  Profile heading read failed: {type(exc).__name__}: {exc}", flush=True)
        return False


def open_button_visible(driver: webdriver.Remote, point: list[int]) -> bool:
    """True only when the word OPEN is read on the button at ``point``.

    The profile's TRADE icon can overlap the gift card's OPEN position.
    Require the OPEN label before tapping.
    """
    try:
        image = screenshot_image(driver)
        if not isinstance(image, Image.Image):
            return False
        rect = driver.get_window_rect()
        scale = image.width / float(rect["width"])
        px, py = point[0] * scale, point[1] * scale
        for box in gbl_vision.recognize(image):
            if box.confidence < 0.4 or gbl_vision.normalize(box.text) != "open":
                continue
            cx, cy = box.x + box.width / 2, box.y + box.height / 2
            if abs(cx - px) <= 80 * scale and abs(cy - py) <= 30 * scale:
                return True
        return False
    except Exception:
        return False


def stamp_button_point(driver: webdriver.Remote) -> list[int] | None:
    """The postcard's "OPEN AND STAMP" button in logical points, or None."""
    try:
        image = screenshot_image(driver)
        if not isinstance(image, Image.Image):
            return None
        box = gift_android.stamp_label(gbl_vision.recognize(image))
        if box is None:
            return None
        scale = image.width / float(driver.get_window_rect()["width"])
        return [int(round(box.center_x / scale)), int(round(box.center_y / scale))]
    except Exception:  # noqa: BLE001 - an unread screen is a plain OPEN
        return None


def open_with_stamp(driver: webdriver.Remote, points: dict) -> bool:
    """Hold "OPEN AND STAMP" if that is the postcard's button; True when it was.

    A tap does nothing on that button (moto-g, 4 Dec 2026); it has to be held.
    """
    point = stamp_button_point(driver)
    if point is None:
        return False
    for hold in gift_android.STAMP_HOLD_SECONDS:
        print(f'  "Open and Stamp" gift: holding the button for {hold:.0f}s', flush=True)
        driver.execute_script("mobile: touchAndHold", {"x": point[0], "y": point[1], "duration": hold})
        time.sleep(gift_android.STAMP_SETTLE)
        again = stamp_button_point(driver)
        if again is None:
            print("  Stamped and opened", flush=True)
            return True
        point = again
    print('  "Open and Stamp" is still up after holding it; leaving this gift unopened', flush=True)
    if "CLOSE_BTN" in points:
        tap(driver, points["CLOSE_BTN"])
        time.sleep(2)
    return True


def incoming_postcard_visible(driver: webdriver.Remote) -> bool:
    """Read the incoming gift card's OPEN button independently of calibration."""
    try:
        image = screenshot_image(driver)
        if not isinstance(image, Image.Image):
            return False
        crop = (image.width // 5, int(image.height * .73), image.width * 4 // 5, int(image.height * .90))
        boxes = gbl_vision.recognize(image, crop)
        return any(gbl_vision.normalize(box.text) == "open" and box.confidence >= .4 for box in boxes)
    except Exception:
        return False


def bag_full_visible(driver: webdriver.Remote) -> bool:
    """Recognize the full Item Bag notice without pressing its upgrade button."""
    try:
        boxes = gbl_vision.recognize(screenshot_image(driver))
    except (gbl_vision.VisionOCRError, OSError):
        return False
    text = gbl_vision.normalize(" ".join(gbl_vision.lines(boxes, 0.4)))
    return gift_android.BAG_FULL_PHRASE in text


def friend_name(driver: webdriver.Remote) -> str | None:
    """The trainer name at the top of a friend's profile or gift card, or None.

    The tallest line of text in the top third; any failure is None, which only
    means this cycle cannot be compared with the last.
    """
    try:
        image = screenshot_image(driver)
        if not isinstance(image, Image.Image):
            return None
        boxes = gbl_vision.recognize(image, (0, 0, image.width, image.height // 3))
        named = [box for box in boxes if box.confidence >= 0.4 and len(box.text.strip()) >= 3]
        if not named:
            return None
        return max(named, key=lambda box: box.height).text.strip()
    except Exception:
        return None


def save_failure_frame(driver: webdriver.Remote, label: str) -> None:
    """Keep the screen a failed cycle stopped on: the log alone never says."""
    path = ARTIFACT_ROOT / "gifts" / f"ios-failed-{time.strftime('%H%M%S')}-{label}.png"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        screenshot_image(driver).save(path)
        print(f"  Saved the failed screen: {path}", flush=True)
    except Exception as exc:  # evidence only, never a reason to stop
        print(f"  Could not save the failed screen: {exc}", flush=True)


GAME_CRASH_RELAUNCHES = 2
GAME_LOAD_SECONDS = 35.0


def game_crashed(exc: BaseException) -> bool:
    """WebDriverAgent's word for a game that is no longer running."""
    return "is not running, possibly crashed" in str(exc)


def relaunch_game(driver: webdriver.Remote, config: dict[str, Any], bundle_id: str) -> None:
    """Starts the game again, waits out its splash and walks Map -> Avatar ->
    Friends, so the gift loop starts from the list as it does after the
    starter's walk.  Its own recovery would tap NEXT_FRIEND_BTN on the map."""
    points = coordinates(config)
    missing = [key for key in MAP_RECOVERY_KEYS if key not in points]
    if missing:
        raise GifterError(f"Pokemon GO crashed and the config has no {', '.join(missing)} to walk back")
    driver.execute_script("mobile: activateApp", {"bundleId": bundle_id})
    time.sleep(GAME_LOAD_SECONDS)
    for _ in range(3):
        if is_friends_list(driver):
            return
        tap(driver, points["AVATAR_BTN"])
        time.sleep(GUARD_RECOVER_DELAY * 2)
        tap(driver, points["FRIENDS_TAB_BTN"])
        if wait_for_screen_state(driver, True):
            print("Back on the friends list after the relaunch", flush=True)
            return
        time.sleep(5.0)
    raise GifterError("Pokemon GO was relaunched but the friends list never came up")


def run_gifts_v3(
    driver: webdriver.Remote,
    config: dict[str, Any],
    count: int,
    guard: bool,
    dry_run: bool,
    all_mode: bool = False,
) -> int:
    """Run the gift flow with explicit, verified screen transitions.

    OPEN can return directly to the friend profile (notably when the daily
    open limit has been reached).  On the short iPhone viewport, tapping
    CLOSE_BTN from that state hits TRADE.  Every close and send below is
    therefore gated on the screen that is actually visible.
    """
    points = coordinates(config)
    scroll = friend_close_scroll(config)
    probe = friend_close_probe(config)
    delay_modifier = float(config.get("delay_modifier", 0))
    send_min_saturation = float(config.get("send_button_min_saturation", 60))
    completed = 0
    failures = 0
    idle_cycles = 0
    open_only = 0
    # A repeated open on the same friend is no progress after the cap.
    last_friend: str | None = None
    outgoing_available = True
    # Last cycle's read of this friend's row. The send half never consults it.
    open_allowed = True
    # An unclassified refusal switches to send-only. A verified full bag
    # ends this leg so Starter can clear it.
    opens_refused = False

    def pause(seconds: float, modified: bool = False) -> None:
        extra = delay_modifier if modified else 0
        time.sleep(max(seconds + extra, 0))

    def log_tap(name: str) -> None:
        x, y = points[name]
        print(f"  {name}: ({x}, {y})", flush=True)
        if not dry_run:
            tap(driver, points[name])

    def friend_profile_visible() -> bool:
        if is_friends_list(driver):
            return False
        # The friend action row can overlap OPEN_BTN on short viewports.
        # Check the profile heading if color alone is ambiguous.
        if point_saturation(driver, points["OPEN_BTN"]) < 35:
            return True
        return friendship_heading_visible(driver)

    def selected_gift_visible() -> tuple[bool, float]:
        saturation = point_saturation(driver, points["SEND_BTN"])
        return saturation >= send_min_saturation, saturation

    def wait_for_selected_gift() -> tuple[bool, float]:
        for attempt in range(SEND_READY_ATTEMPTS):
            active, saturation = selected_gift_visible()
            if active:
                return active, saturation
            if attempt + 1 < SEND_READY_ATTEMPTS:
                time.sleep(1)
        return active, saturation

    def wait_for_friend_profile() -> bool:
        for attempt in range(OPEN_SETTLE_ATTEMPTS):
            if friend_profile_visible():
                return True
            if attempt + 1 < OPEN_SETTLE_ATTEMPTS:
                time.sleep(1)
        return False

    def close_incoming_postcard() -> bool:
        if not incoming_postcard_visible(driver):
            return False
        print("  Incoming gift is on screen; closing it before advancing", flush=True)
        log_tap("CLOSE_BTN")
        pause(2, modified=True)
        if not wait_for_friend_profile():
            raise GifterError("Could not return to the friend profile from an incoming gift")
        return True

    def sent_is_confirmed() -> bool:
        for attempt in range(SEND_CONFIRM_ATTEMPTS):
            if friend_profile_visible() and send_gift_point(driver) is None:
                return True
            if attempt + 1 < SEND_CONFIRM_ATTEMPTS:
                time.sleep(SEND_CONFIRM_PAUSE)
        return False

    def open_next_friend() -> bool:
        """Open the next friend, and say whether their gift may be opened.

        An unreadable list, --no-guard or --dry-run taps the configured point
        and allows the open: standing down leaves the cycle as it was.
        """
        point = points["NEXT_FRIEND_BTN"]
        choice = FriendRowChoice(point, True)
        if guard and not dry_run:
            image = screenshot_image(driver)
            rect = driver.get_window_rect()
            choice = choose_friend_row(image, point, image.height / rect["height"])
        for note in choice.notes:
            print(f"  {note}", flush=True)
        x, y = choice.point
        print(f"  NEXT_FRIEND_BTN: ({x}, {y})", flush=True)
        if not dry_run:
            tap(driver, choice.point)
        return choice.open_allowed

    def save_refused_frame() -> None:
        try:
            OPEN_REFUSED_SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
            screenshot_image(driver).save(OPEN_REFUSED_SCREENSHOT)
            print(f"  Saved the refused-open screen: {OPEN_REFUSED_SCREENSHOT}", flush=True)
        except Exception as exc:  # the frame is evidence, never a reason to stop
            print(f"  Could not save the refused-open screen: {exc}", flush=True)

    def stop_if_bag_full() -> None:
        if not bag_full_visible(driver):
            return
        save_refused_frame()
        if os.environ.get(gift_android.CLEAR_BAG_ENV):
            marker = gift_android.bag_full_marker(device_config(config)["udid"])
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S"))
        raise gift_android.BagFullStop("the Item Bag is full")

    def open_incoming_gift() -> bool:
        """Open a waiting gift and land on the friend profile; False if none.

        A refused open also returns False, from the friend profile, with
        opens_refused set.
        """
        nonlocal opens_refused
        if not colored_action_available(driver, points["OPEN_BTN"]):
            return False
        if friendship_heading_visible(driver):
            # The profile action row can put TRADE directly under OPEN_BTN.
            return False
        if not open_button_visible(driver, points["OPEN_BTN"]):
            print("  No OPEN label read on the button; not tapping it", flush=True)
            return False
        log_tap("OPEN_BTN")
        pause(3, modified=True)
        stop_if_bag_full()
        # Allow time for gift rewards to clear before deciding to tap CLOSE.
        if wait_for_friend_profile() or wait_for_friend_profile():
            print(
                "  OPEN returned to the friend profile; skipping CLOSE_BTN",
                flush=True,
            )
        else:
            stop_if_bag_full()
            print("  Incoming-gift screen still open; closing it", flush=True)
            save_refused_frame()
            log_tap("CLOSE_BTN")
            pause(2, modified=True)
            if not friend_profile_visible():
                if is_friends_list(driver) or not colored_action_available(
                    driver, points["OPEN_BTN"]
                ):
                    raise GifterError(
                        "OPEN did not reach the friend profile; stopped before "
                        "tapping Send Gift"
                    )
                # Back on the gift it would not open. A second CLOSE leaves it
                # for the profile; a card that will not move is no refusal.
                print("  Back on the unopened gift; closing it", flush=True)
                log_tap("CLOSE_BTN")
                pause(2, modified=True)
                if not friend_profile_visible():
                    raise GifterError(
                        "OPEN did not reach the friend profile; stopped before "
                        "tapping Send Gift"
                    )
                opens_refused = True
                print(
                    "  OPEN was refused without a verified full Item Bag notice; "
                    "sending without opening for the rest of the run",
                    flush=True,
                )
                return False
        return True

    for gift_number in range(1, count + 1):
        if all_mode and goplus_schedule.worker_due():
            print("GO Plus reconnect due; pausing between friends", flush=True)
            break
        try:
            label = str(gift_number) if all_mode else f"{gift_number}/{count}"
            print(f"Gift {label}", flush=True)
            opened = False
            sent = False
            friend: str | None = None

            if guard and not dry_run:
                ensure_screen(driver, points, "OPEN_BTN", scroll, probe)
                friend = friend_name(driver)

            if dry_run:
                for name in (
                    "OPEN_BTN",
                    "SEND_GIFT_BTN",
                    "FIRST_GIFT_BTN",
                    "SEND_BTN",
                    "FRIEND_CLOSE_BTN",
                    "SORT_BTN",
                    "CAN_RECEIVE_GIFT_BTN",
                    "SORT_BTN",
                    "CAN_RECEIVE_GIFT_BTN",
                    "NEXT_FRIEND_BTN",
                ):
                    log_tap(FALLBACK_KEYS.get(name, name))
                completed += 1
                continue

            if open_allowed and not opens_refused:
                opened = open_incoming_gift()
                if not opened and not opens_refused:
                    print("  No incoming gift to open; continuing Send Gift", flush=True)
                    if not friend_profile_visible():
                        # The card was still painting when OPEN_BTN was sampled, so it
                        # read grey. The screen has settled by the time we get here:
                        # open it rather than refuse a friend who does have one waiting.
                        print("  Incoming gift painted late; opening it now", flush=True)
                        opened = open_incoming_gift()
            else:
                reason = (
                    "opens were refused earlier this run"
                    if opens_refused
                    else "the row is highlighted"
                )
                print(f"  Leaving this gift unopened; {reason}", flush=True)
                # A visible gift card covers the profile. Wait for a fading
                # profile to settle before deciding whether to close a card.
                if not friend_profile_visible() and (
                    open_button_visible(driver, points["OPEN_BTN"])
                    or not wait_for_friend_profile()
                ):
                    print("  Closing the unopened gift", flush=True)
                    log_tap("CLOSE_BTN")
                    pause(2, modified=True)

            # Poll for the profile after a transition.
            if not wait_for_friend_profile():
                raise GifterError(
                    "Not on the friend profile before Send Gift; stopped without "
                    "tapping another control"
                )

            gift_point = send_gift_point(driver)
            if gift_point is not None:
                print(f"  SEND_GIFT_BTN: ({gift_point[0]}, {gift_point[1]}) found on screen", flush=True)
                tap(driver, gift_point)
                pause(2, modified=True)

                log_tap("FIRST_GIFT_BTN")
                pause(1.5)

                send_active, send_saturation = wait_for_selected_gift()
                if not send_active:
                    # A tap that landed while the picker was still sliding in
                    # selects nothing; one more is cheaper than ending the run.
                    print(
                        "  SEND_BTN still grey "
                        f"(saturation {send_saturation:.1f}); tapping the first gift again",
                        flush=True,
                    )
                    log_tap("FIRST_GIFT_BTN")
                    pause(1.5)
                    send_active, send_saturation = wait_for_selected_gift()
                if not send_active:
                    if not close_incoming_postcard() and not friendship_heading_visible(driver):
                        print(
                            "  No selected outgoing gift: "
                            f"SEND_BTN saturation {send_saturation:.1f} "
                            f"(< {send_min_saturation:.1f})",
                            flush=True,
                        )
                        log_tap("CLOSE_BTN")
                        pause(2, modified=True)
                        if not close_incoming_postcard():
                            if not wait_for_friend_profile():
                                raise GifterError("Could not leave the outgoing-gift picker after no gift was selected")
                            outgoing_available = False
                            print("Stopping: no selectable outgoing gift remains", flush=True)
                else:
                    print(
                        f"  SEND_BTN active (saturation {send_saturation:.1f})",
                        flush=True,
                    )
                    log_tap("SEND_BTN")
                    if not sent_is_confirmed():
                        retry_active, retry_saturation = selected_gift_visible()
                        if retry_active:
                            print(
                                "  Send not yet confirmed; retrying the still-visible "
                                f"SEND_BTN (saturation {retry_saturation:.1f})",
                                flush=True,
                            )
                            log_tap("SEND_BTN")
                        if not sent_is_confirmed():
                            raise GifterError(
                                "Gift send was not confirmed; stopped without "
                                "reporting a false send"
                            )
                    sent = True
                    print("  Gift send confirmed", flush=True)
            else:
                print("  Friend cannot receive a gift; advancing", flush=True)

            if scroll is not None:
                print(
                    f"  scrolling the friend screen clear of its close button: {scroll}",
                    flush=True,
                )
                if not scroll_to_close(driver, scroll, probe):
                    raise GifterError(
                        "Friend screen did not scroll clear of its close button; "
                        "stopped instead of tapping the action row"
                    )
            log_tap("CLOSE_BTN")
            pause(2, modified=True)
            if not wait_for_screen_state(driver, True):
                raise GifterError(
                    "Friend close did not return to the friends list; stopped before "
                    "sorting"
                )

            completed += 1
            failures = 0
            if not outgoing_available:
                return completed
            open_only = open_only + 1 if (opened and not sent) else 0
            repeat = friend is not None and friend == last_friend
            if repeat and opened and not sent:
                print(f"  Same friend as last cycle ({friend}); that open went nowhere", flush=True)
            last_friend = friend
            progressed = sent or (opened and not repeat and open_only <= OPEN_ONLY_LIMIT)
            idle_cycles = 0 if progressed else idle_cycles + 1
            if idle_cycles >= IDLE_CYCLE_LIMIT:
                print(
                    f"Stopping: {idle_cycles} friends in a row had no gift to open "
                    "and could not be sent one; nothing is left to do",
                    flush=True,
                )
                return completed
            if not sent and not colored_action_available(
                driver, points["SORT_BTN"]
            ):
                raise GifterError("Friends list controls are not active after closing friend")

            for name in (
                "SORT_BTN",
                "CAN_RECEIVE_GIFT_BTN",
                "SORT_BTN",
                "CAN_RECEIVE_GIFT_BTN",
            ):
                log_tap(name)
                pause(1.5)
            # The one step that picks its own point: it steps over a friend pinned
            # by a remote trade, and reads the halo off the row it does open.
            open_allowed = open_next_friend()
            pause(2, modified=True)

            if opened or sent:
                continue
        except gift_android.BagFullStop as exc:
            print(f"  Stopping: {exc}", flush=True)
            return completed
        except GifterError as exc:
            failures += 1
            print(f"  Skipping this friend: {exc}", flush=True)
            if not dry_run:
                save_failure_frame(driver, f"cycle-{gift_number}")
            # Skipping costs taps to get back to the friends list, and under
            # --no-guard there is no sanctioned way to check what is on screen
            # first. So without the guard a failed cycle stays fatal, as it was
            # before, rather than tapping a screen nobody has identified.
            # An empty bag already ended the run; the close that then failed is
            # no reason to go on opening friends who can be sent nothing.
            if failures >= GIFT_CYCLE_RETRIES or not guard or not outgoing_available:
                raise
            # The friends list is the screen every cycle starts from, so
            # getting back to it is what lets the next friend be tried at all.
            try:
                ensure_screen(driver, points, "SORT_BTN", scroll, probe)
            except GifterError:
                # Recovery failing means the phone is wedged rather than this
                # friend being awkward, so the run still stops here. Report
                # what actually went wrong, not the cleanup that then failed.
                raise exc from None
            open_allowed = open_next_friend()
            pause(2, modified=True)

    return completed


def main() -> int:
    def parse_args() -> argparse.Namespace:
        parser = argparse.ArgumentParser()
        parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--count", type=int)
        group.add_argument("--all", action="store_true")
        parser.add_argument("--max-cycles", type=int, default=100, help="Safety cap for --all")
        parser.add_argument("--check", action="store_true", help="Connect and save screenshot only")
        parser.add_argument("--screenshot", type=Path, default=DEFAULT_SCREENSHOT)
        parser.add_argument("--dry-run", action="store_true", help="Print configured taps without tapping")
        parser.add_argument("--no-guard", action="store_true")
        args = parser.parse_args()
        if args.count is None and not args.all and not args.check:
            args.all = True
        return args

    args = parse_args()
    if args.count is not None and args.count < 1:
        raise GifterError("--count must be positive")
    if args.max_cycles < 1:
        raise GifterError("--max-cycles must be positive")
    config = load_config(args.config)
    device = device_config(config)
    lock_handle = acquire_direct_device_lock(device["udid"])
    driver: webdriver.Remote | None = None
    try:
        driver, rect = connect_ready(config)
        try:
            bundle_id = device.get("bundle_id", "com.nianticlabs.pokemongo")
            driver.execute_script("mobile: activateApp", {"bundleId": bundle_id})
            time.sleep(1.0)
        except Exception:
            pass
        image = screenshot_image(driver)
        print(
            f"Connected: viewport {rect['width']}x{rect['height']} points; "
            f"screenshot {image.width}x{image.height} pixels"
        )
        if args.check:
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            image.save(args.screenshot)
            print(f"Saved {args.screenshot}")
            return 0
        if args.count is None and not args.all:
            raise GifterError("Use --count N, --all, or --check")
        requested = args.max_cycles if args.all else args.count
        relaunches = 0
        while True:
            try:
                completed = run_gifts_v3(
                    driver,
                    config,
                    requested,
                    not args.no_guard,
                    args.dry_run,
                    all_mode=args.all,
                )
                break
            except Exception as exc:
                if relaunches >= GAME_CRASH_RELAUNCHES or not game_crashed(exc):
                    raise
                relaunches += 1
                print(f"Pokemon GO crashed ({type(exc).__name__}); relaunching it "
                      f"({relaunches}/{GAME_CRASH_RELAUNCHES}) and carrying on", flush=True)
                relaunch_game(driver, config, device.get("bundle_id", "com.nianticlabs.pokemongo"))
        print(f"Completed {completed} gift cycle(s)", flush=True)
        return 0
    finally:
        try:
            if driver is not None:
                close_driver(driver)
        finally:
            try:
                if starter_ios_session.directory(device["udid"]) is None:
                    ios_wda_cleanup.stop_wda_runner(device["udid"])
            finally:
                release_direct_device_lock(lock_handle)


if __name__ == "__main__":
    from . import fleet_entrypoint
    raise SystemExit(fleet_entrypoint.run_worker_module(main, 'gifts', 'gift.py'))
