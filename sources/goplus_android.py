#!/usr/bin/env python3
"""Reconnect the Pokémon GO Plus from the map on each Android phone."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from typing import Any, Sequence

from PIL import Image

from . import config_paths, gbl_vision, pokemon_fleet, screen_router

GAME_PACKAGE = 'com.nianticlabs.pokemongo'

# Use a handset calibration when the map is visible but the disc is obscured.
ACCESSORY_KEY = 'ACCESSORY_BTN'

# --- The accessory disc ---
# The disc is a cap of red over a dark base, and the game draws it in two
# ways: a muted dusty rose on a phone whose wearable is not connected, and
# the classic bright red over white with a green centre on one that is.  The
# cap is read in both cases, because both are red over a dark base.
#
# Only the strip the disc can be in is read: the pink research badge further
# down the right-hand column is the same colour and sits lower than the band.
ACCESSORY_BAND_X = (0.85, 0.98)
ACCESSORY_BAND_Y = (0.08, 0.18)
# Under the Party Play member cards; ends above the Max Battle / Rocket icons.
PARTY_PLAY_BAND_Y = (0.17, 0.33)
ACCESSORY_MIN_PIXELS = 200     # a cap this size is a disc, not a map pin
ACCESSORY_MIN_ASPECT = 1.4      # a cap is much wider than it is tall
ACCESSORY_MAX_ASPECT = 6.0
ACCESSORY_MAX_WIDTH = 0.09     # of the screen width, so a badge cannot pass
# The disc's centre sits at 0.913-0.915 of the width on every phone measured
# (SE, 17 Pro Max, razr, moto-g; 2 Dec).  In Party Play the last member card's
# avatar sits at 0.87 inside the usual strip, and a red mask there was pressed
# as the disc on the Pro Max (2 Dec), so a cap must be centred in this column.
ACCESSORY_CENTER_X = (0.895, 0.94)
# The disc's round centre button sits on the cap's lower edge: navy while no
# accessory is connected, green once one is.  The lower half is light blue
# (disconnected) or white (connected), never navy: a check that wanted navy
# there took the real disc for a hot-air balloon and hid it on every phone
# (21 and 22 Dec 2026, "Go Plus button is missing from the map" on all five).
DISC_CENTRE_RADIUS = 0.006     # of the screen width; well inside the button
DISC_CENTRE_SHARE = 0.6

# The Android pairing activities seen on the sample Android handsets.
DIALOG_PACKAGES = {'com.android.settings', 'com.android.bluetooth', 'com.oplus.wirelesssettings'}
DIALOG_MARKERS = ('go plus', 'pokeball plus', 'poké ball plus')
DIALOG_BUTTONS = ('pair', 'pair & connect')

POLL_GAP = 2.0
DISC_LOOKS = 6
DISC_LOOK_GAP = 2.0
# The game's friend banners drop over the top of the map, under the status bar.
BANNER_BAND_Y = (0.035, 0.17)
DEFAULT_TIMEOUT = 180.0
# A press the game takes starts its Bluetooth LE scan at once; every connect
# on ph-1 on 26 Nov began with one.  A press that lands while the resumed game
# is not yet taking input starts none, and the old code then waited out its
# whole timeout ("the game did not connect after the map tap", ph-1 and
# oneplus, 26 Nov).  Such a press is repeated.
PRESS_CHECK = 12.0
PRESS_FALLBACK = 40.0   # when this Android's dump has no scan counts
MAX_PRESSES = 3
# A press can also reach the game, start its scan and still bring up no link:
# the accessory is asleep, or it answered a different one.  Nothing above
# repeats that press, so the phone sat out its whole timeout and reported
# "the game did not connect after 1 press(es)" (the OnePlus, 6 Dec 2026,
# 15:54 and 16:59).  A saved bond is no sign the last press reached anything,
# so after this long with no link the disc is pressed again.
PRESS_STALL = 45.0
# ph-1's link died 12 s after it came up (reason=8, 26 Nov) while a 5 s settle had
# already called it connected; a connection must outlast this to count.
CONNECTION_SETTLE = 20.0
UI_DUMP_TIMEOUT = 8

ADDRESS = re.compile(r'\b((?:[0-9A-Fa-f]{2}|[Xx]{2})(?::(?:[0-9A-Fa-f]{2}|[Xx]{2})){5})\b')
# Every Pokemon GO Plus in the fleet reports the same vendor prefix.  It is a
# fallback: where the system names the device, the name is used instead.
GO_PLUS_PREFIX = '98:B6:E9'
GO_PLUS_NAMES = ('pokemon go plus', 'pokémon go plus', 'pokeball plus', 'poké ball plus')


class GoPlusError(Exception):
    """A phone could not be paired, or could not be read."""


@dataclass
class BluetoothState:
    """Live bonds and the game's current Bluetooth LE connections."""

    bonded: dict[str, str] = field(default_factory=dict)
    game_connections: set[str] = field(default_factory=set)
    scans_started: int | None = None   # the game's Bluetooth LE scans since boot

    def connected(self) -> set[str]:
        # The game's own GATT client links only to its catch accessories.
        # Some accessories connect without bonding. Requiring a bond
        # would treat a working connection as a timeout.
        return set(self.game_connections)


def is_go_plus_name(name: str) -> bool:
    return any(marker in name.casefold() for marker in GO_PLUS_NAMES)


def _is_real_mac(address: str) -> bool:
    return any(part.upper() != 'XX' for part in address.split(':'))


def parse_bluetooth(dump: str) -> BluetoothState:
    """Read the current tables. Android logs may be redacted or newest-first."""
    state = BluetoothState()
    in_bonded = False
    in_game_client = False
    in_connections = False
    in_gatt = False
    stack_open: set[str] = set()
    for line in dump.splitlines():
        value = line.strip()
        if value.startswith('--- BEGIN:BTSNOOP'):
            break
        if value.startswith('stack::gatt'):
            entry = ADDRESS.search(value)
            if entry and _is_real_mac(entry.group(1)):
                address = entry.group(1).upper()
                if ('state: GATT_CH_OPEN' in value and 'ACL holders' in value
                        and GAME_PACKAGE in value.split('ACL holders', 1)[1]):
                    stack_open.add(address)
                else:
                    stack_open.discard(address)
        if re.fullmatch(r'Bonded devices:(?:\s+\d+)?', value):
            in_bonded = True
            continue
        if in_bonded:
            entry = ADDRESS.match(value)
            if entry:
                if _is_real_mac(entry.group(1)):
                    name = value.rsplit(']', 1)[-1].strip() if ']' in value else ''
                    state.bonded[entry.group(1).upper()] = name
                continue
            if value.startswith('['):
                continue
            in_bonded = False
        if value.rstrip(':') == 'GATT Client Map':
            in_gatt = True
            continue
        if not in_gatt:
            continue
        if value.startswith(('GATT Server Map', 'GATT Handle Map')):
            in_gatt = in_game_client = in_connections = False
            continue
        if re.fullmatch(r'  \S+(?: \(Registered\))?', line):
            in_game_client = value.split()[0] == GAME_PACKAGE
            in_connections = False
        elif in_game_client:
            if value.startswith('Connections:'):
                in_connections = True
            elif in_connections:
                entry = ADDRESS.search(value)
                if entry and _is_real_mac(entry.group(1)):
                    state.game_connections.add(entry.group(1).upper())
                else:
                    in_connections = False
    if not state.game_connections and stack_open:
        state.game_connections.update(stack_open)
    state.scans_started = game_scans_started(dump)
    return state


def game_scans_started(dump: str) -> int | None:
    """How many Bluetooth LE scans the game has started, or None when unlisted."""
    in_scanners = False
    in_game = False
    for line in dump.splitlines():
        value = line.strip()
        if value.startswith('--- BEGIN:BTSNOOP'):
            break
        if value == 'GATT Scanner Map':
            in_scanners = True
            continue
        if not in_scanners:
            continue
        if value.startswith(('GATT Client Map', 'GATT Server Map', 'GATT Handle Map')):
            break
        if re.fullmatch(r'  \S+(?: \(\w+\))*', line):
            in_game = value.split()[0] == GAME_PACKAGE
            continue
        if in_game:
            match = re.match(r'LE scans \(started/stopped\)\s*:\s*(\d+)', value)
            if match:
                return int(match.group(1))
    return None


def _is_cap(pixel: tuple[int, int, int]) -> bool:
    """The accessory disc's red cap, in either of the game's two drawings."""
    red, green, blue = pixel
    return red > 110 and green < 140 and blue < 170 and red > green + 25


def find_accessory_disc(image: Image.Image) -> list[int] | None:
    """The map's accessory disc, in image pixels, or None when it is not there.

    The cap is a wide, flat-topped red arc: wider than it is tall, and the
    largest red patch in the strip of the map's top-right corner.  The disc's
    centre is the cap's middle across and its lower edge down, because the
    cap is the disc's upper half.  Each red patch is measured on its own: a
    red gym and an egg beside the SE's disc once stretched one box over all
    the red in the strip until it read as too square (26 Nov).

    In Party Play the members' cards sit across the top of the map and push
    the disc down (0.215h to 0.295h on all four phones, 2 Dec), so the lower
    strip is read when the usual one holds no disc.
    """
    for band in (ACCESSORY_BAND_Y, PARTY_PLAY_BAND_Y):
        found = _disc_in_band(image, band)
        if found is not None:
            return found
    return None


def _is_disc_centre(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    navy = red < 90 and 50 <= green < 120 and 80 <= blue < 160 and blue > green + 15 and blue > red + 40
    lit = green >= 170 and green - red >= 90 and green - blue >= 70
    return navy or lit


def _has_disc_centre(pixels, point: list[int], width: int, height: int) -> bool:
    """Whether the disc's navy or green centre button is under this cap."""
    x, y = point
    radius = max(2, round(width * DISC_CENTRE_RADIUS))
    samples = [pixels[i, j]
               for j in range(max(0, y - radius), min(height, y + radius + 1))
               for i in range(max(0, x - radius), min(width, x + radius + 1))]
    return sum(map(_is_disc_centre, samples)) >= DISC_CENTRE_SHARE * len(samples)


def _has_plus_centre(pixels, left: int, top: int, right: int, bottom: int,
                     width: int, height: int) -> bool:
    """Whether the tilted GO Plus+ disc's bright blue button and white lower half sit here."""
    cx = (left + right) // 2
    cap_w = max(1, right - left)
    cap_h = max(1, bottom - top)
    radius = max(4, round(width * 0.012))
    blue = 0
    for j in range(max(0, top), min(height, bottom + radius)):
        for i in range(max(0, cx - radius), min(width, cx + radius + 1)):
            r, g, b = pixels[i, j]
            if r < 90 and 120 <= g <= 210 and b >= 195 and b - r >= 120:
                blue += 1
    if blue < 15:
        return False
    white = 0
    half_w = max(4, cap_w // 2)
    for j in range(max(0, bottom - 2), min(height, bottom + cap_h + 4)):
        for i in range(max(0, cx - half_w), min(width, cx + half_w + 1)):
            if min(pixels[i, j]) >= 195:
                white += 1
    return white >= 25


def _disc_in_band(image: Image.Image, band: tuple[float, float]) -> list[int] | None:
    width, height = image.size
    pixels = image.convert('RGB').load()
    x_from, x_to = int(width * ACCESSORY_BAND_X[0]), int(width * ACCESSORY_BAND_X[1])
    y_from, y_to = int(height * band[0]), int(height * band[1])
    red ={(x, y) for y in range(y_from, y_to) for x in range(x_from, x_to) if _is_cap(pixels[x, y])}
    best: list[int] | None = None
    best_size = 0
    while red:
        seed = red.pop()
        patch = [seed]
        stack = [seed]
        while stack:
            x, y = stack.pop()
            for step in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if step in red:
                    red.remove(step)
                    patch.append(step)
                    stack.append(step)
        if len(patch) < ACCESSORY_MIN_PIXELS or len(patch) <= best_size:
            continue
        xs = [x for x, _ in patch]
        ys = [y for _, y in patch]
        left, right = min(xs), max(xs)
        top, bottom = min(ys), max(ys)
        cap_width = right - left
        aspect = cap_width / float(max(bottom - top, 1))
        if not ACCESSORY_MIN_ASPECT <= aspect <= ACCESSORY_MAX_ASPECT:
            continue
        if cap_width > ACCESSORY_MAX_WIDTH * width:
            continue
        if not ACCESSORY_CENTER_X[0] <= (left + right) / 2 / width <= ACCESSORY_CENTER_X[1]:
            continue
        point = [(left + right) // 2, bottom]
        if not (_has_disc_centre(pixels, point, width, height)
                or _has_plus_centre(pixels, left, top, right, bottom, width, height)):
            continue
        best, best_size = point, len(patch)
    return best


def accessory_point(image: Image.Image, mapped: list[int] | None = None) -> list[int] | None:
    """Where to press the accessory disc: the picture first, the config next."""
    found = find_accessory_disc(image)
    if found is not None:
        return found
    if mapped is not None and len(mapped) == 2:
        return list(mapped)
    return None


def top_banner(image: Image.Image) -> bool:
    """True when a text banner covers the top of the map, where the disc sits."""
    top, bottom = (int(image.height * value) for value in BANNER_BAND_Y)
    band = image.crop((0, top, image.width, bottom))
    return any(sum(ch.isalpha() for ch in box.text) >= 8 for box in gbl_vision.recognize(band))


def game_connection_error(image: Image.Image) -> bool:
    """Recognize the game's immediate Go Plus connection error sheet."""
    lower_half = image.crop((0, image.height // 2, image.width, image.height))
    text = ' '.join(box.text.casefold() for box in gbl_vision.recognize(lower_half))
    return 'having trouble' in text and 'connecting to your pok' in text


def pairing_dialog_button(xml: str) -> list[int] | None:
    """The centre of the Android pairing dialog's button, or None.

    The dialog is only acted on when it names the wearable, so a "Pair" or
    "Allow" belonging to anything else in the system is left alone.
    """
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return None
    nodes = [node for node in root.iter('node') if node.get('package') in DIALOG_PACKAGES]
    text = ' '.join(
        ' '.join(filter(None, (node.get('text'), node.get('content-desc')))).lower()
        for node in nodes
    )
    if not any(marker in text for marker in DIALOG_MARKERS):
        return None
    for node in nodes:
        label = (node.get('text') or node.get('content-desc') or '').strip().lower()
        if label not in DIALOG_BUTTONS:
            continue
        bounds = node.get('bounds') or ''
        match = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', bounds)
        if not match:
            continue
        left, top, right, bottom = (int(value) for value in match.groups())
        return [(left + right) // 2, (top + bottom) // 2]
    return None


async def bluetooth_state(device: Any) -> BluetoothState:
    """The phone's Bluetooth state, read from the system."""
    dump = await device.shell('dumpsys bluetooth_manager')
    return parse_bluetooth(dump or '')


async def accept_pairing_dialog(device: Any, tap: Any) -> bool:
    """Read a fresh Android dialog before tapping its Pair button."""
    path = '/data/local/tmp/pogo-goplus-pairing.xml'
    xml = await device.shell(
        f'rm -f {path}; timeout {UI_DUMP_TIMEOUT} uiautomator dump {path} >/dev/null '
        f'&& cat {path}; rm -f {path}'
    )
    point = pairing_dialog_button(xml or '')
    if point is None:
        return False
    await tap(point)
    return True


async def reconnect(phone: Any, device: Any, *, timeout: float) -> str:
    """Connect from the map and confirm a stable live game connection."""
    has_dismiss = hasattr(phone, 'dismiss_pairing')
    previous_dismiss = getattr(phone, 'dismiss_pairing', True)
    if has_dismiss:
        phone.dismiss_pairing = False
    try:
        return await _reconnect(phone, device, timeout=timeout)
    finally:
        if has_dismiss:
            phone.dismiss_pairing = previous_dismiss


async def _reconnect(phone: Any, device: Any, *, timeout: float) -> str:
    """Connect from the map and confirm a stable live game connection."""
    state = await bluetooth_state(device)
    active = state.connected()
    if active:
        return f'already connected to {", ".join(sorted(active))}'

    target = phone.target
    scans_before: int | None = None
    pressed_at = 0.0
    presses = 0
    # Finish a pairing confirmation left open by a prior attempt before
    # navigation brings the game back over it.
    accepted = await accept_pairing_dialog(device, target.tap)
    if accepted:
        phone.say('accepted the pending Android Go Plus pairing dialog')
    else:
        for attempt in range(2):
            # The map can be visible while its accessory controls are still
            # rendering, and a friend banner ("... have opened your Gifts!")
            # can lie over the disc for a few seconds.  A tap on the banner
            # opens the Notifications page instead (ph-1, 26 Nov), so the
            # calibrated point is used only once no banner covers it.
            point = None
            for _ in range(DISC_LOOKS):
                image = await phone.go_home()
                point = find_accessory_disc(image)
                if point is not None:
                    break
                await asyncio.sleep(DISC_LOOK_GAP)
            if point is None and not await asyncio.to_thread(top_banner, image):
                point = accessory_point(image, target.mapped(ACCESSORY_KEY, image))
            if point is None:
                raise GoPlusError(f'Go Plus button is missing from the map (screen saved: '
                                  f'{phone.save(image, "no-go-plus-button")})')
            # The accessory can reconnect while the map is loading.
            state = await bluetooth_state(device)
            active = state.connected()
            if active:
                return f'already connected to {", ".join(sorted(active))}'
            scans_before = state.scans_started
            await target.tap(point)
            pressed_at = time.monotonic()
            presses = 1
            phone.say(f'pressed the Go Plus button at {point}')
            if attempt:
                break
            # One handset showed this sheet immediately when the running game
            # stopped scanning. A fresh game session restored pairing.
            await asyncio.sleep(0.2)
            image = await target.screenshot()
            if not await asyncio.to_thread(game_connection_error, image):
                break
            phone.say('the game reported a Go Plus connection error; restarting it once')
            await device.shell(f'am force-stop {GAME_PACKAGE}')

    deadline = time.monotonic() + timeout
    stable_since = None
    pending: set[str] = set()
    while True:
        state = await bluetooth_state(device)
        active = state.connected()
        now = time.monotonic()
        if active:
            if active != pending:
                stable_since = now
                pending = active
            if now - stable_since >= CONNECTION_SETTLE:
                return f'connected to {", ".join(sorted(active))}'
        else:
            dropped = bool(pending)
            pending.clear()
            if now >= deadline:
                break
            if dropped and presses < MAX_PRESSES:
                # The link came up and died before it settled: the game shows
                # the accessory as disconnected again, so press once more.
                image = await phone.go_home()
                point = find_accessory_disc(image)
                if point is not None:
                    scans_before = (await bluetooth_state(device)).scans_started
                    await target.tap(point)
                    pressed_at = time.monotonic()
                    presses += 1
                    phone.say(f'the Go Plus dropped {now - stable_since:.0f} s after connecting; '
                              f'pressing the button again at {point} ({presses}/{MAX_PRESSES})')
            elif await accept_pairing_dialog(device, target.tap):
                accepted = True
                phone.say('accepted the Android Go Plus pairing dialog')
            elif presses and not accepted and press_unanswered(state, scans_before, now - pressed_at):
                if presses >= MAX_PRESSES:
                    # All presses produced no Bluetooth scan or bond; stop
                    # immediately instead of sitting idle for the rest of timeout.
                    break
                image = await phone.go_home()
                point = find_accessory_disc(image)
                if point is not None:
                    scans_before = (await bluetooth_state(device)).scans_started
                    await target.tap(point)
                    pressed_at = time.monotonic()
                    presses += 1
                    phone.say(f'the game started no Bluetooth scan; pressing the Go Plus button '
                              f'again at {point} ({presses}/{MAX_PRESSES})')
            elif presses and now - pressed_at >= PRESS_STALL:
                # The press was taken and still no link came up: press again
                # rather than wait out the timeout on one attempt.
                if presses >= MAX_PRESSES:
                    break
                image = await phone.go_home()
                point = find_accessory_disc(image)
                if point is not None:
                    scans_before = (await bluetooth_state(device)).scans_started
                    await target.tap(point)
                    pressed_at = time.monotonic()
                    presses += 1
                    phone.say(f'no connection {PRESS_STALL:.0f} s after the last press; pressing the '
                              f'Go Plus button again at {point} ({presses}/{MAX_PRESSES})')
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(POLL_GAP)

    if accepted:
        raise GoPlusError('Android pairing was confirmed, but the game did not keep a Bluetooth connection')
    if pending:
        raise GoPlusError('the game connection did not stay up long enough to verify')
    raise GoPlusError(f'the game did not connect after {presses or 1} press(es) on the map button')


def press_unanswered(state: BluetoothState, before: int | None, waited: float) -> bool:
    """Whether the last press on the disc looks lost: no scan, no bond, nothing."""
    if waited < PRESS_CHECK:
        return False
    if before is not None and state.scans_started is not None:
        return state.scans_started <= before
    # No scan counts on this Android: only a long silence with no bond says so.
    bonding = any(address.startswith(GO_PLUS_PREFIX) or is_go_plus_name(name)
                  for address, name in state.bonded.items())
    return not bonding and waited >= PRESS_FALLBACK


async def pair_phone(spec: pokemon_fleet.DeviceSpec, device: Any, args: argparse.Namespace) -> str:
    """Run the same reconnect used by starter."""
    if args.plan:
        state = await bluetooth_state(device)
        return ('already connected' if state.connected()
                else 'would press the Go Plus button and check for a live connection')

    from . import starter

    async def work(phone: starter.Phone) -> starter.Report:
        detail = await reconnect(phone, device, timeout=args.timeout)
        return starter.Report('goplus', True, detail)

    report = await starter.with_phone(spec, args, work, sleep_after=not args.no_sleep)
    return report.detail


def _wanted(args: argparse.Namespace, specs: Sequence[pokemon_fleet.DeviceSpec]) -> list[pokemon_fleet.DeviceSpec]:
    """The phones to pair: every Android phone here unless names are given.

    The fleet hands every computer the same arguments, so a run without
    `--devices` means "the phones plugged into this computer", and each
    computer answers for its own.
    """
    wanted = set(args.devices or [])
    if not wanted or 'all' in wanted:
        return list(specs)
    return [spec for spec in specs if spec.name in wanted]


async def run(args: argparse.Namespace) -> int:
    fleet = pokemon_fleet.load_fleet(config_paths.default_config('pokemon-fleet.yaml'))
    specs = [
        spec for spec in fleet.devices.values()
        if spec.enabled and spec.platform == 'android'
    ]
    chosen = _wanted(args, specs)
    androids = await screen_router.attached_androids(chosen)
    here = [spec for spec in chosen if spec.identifier in androids]
    requested = set(args.devices or []) - {'all'}
    skipped = requested - {spec.name for spec in here}
    for name in sorted(skipped):
        print(f"[{name}] not attached to this computer; skipped", flush=True)
    if not here:
        print('No Android phone is attached to this computer')
        return int(bool(skipped))
    print(f'Pairing the Pokemon GO Plus on {len(here)} phone(s): '
          + ', '.join(spec.name for spec in here), flush=True)

    failures = 0
    for spec in here:
        try:
            outcome = await pair_phone(spec, androids[spec.identifier], args)
        except Exception as exc:
            outcome = f'failed: {exc}'
            failures += 1
        print(f'[{spec.name}] {outcome}', flush=True)
    return int(bool(failures or skipped))


def parse_args(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--devices', nargs='+', help='fleet device names to pair (default: every Android phone here)')
    parser.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='seconds to wait for a pairing')
    parser.add_argument('--plan', action='store_true', help='say what would be pressed; pair nothing')
    parser.add_argument('--no-sleep', action='store_true', help='leave displays on after reconnecting')
    parser.add_argument('--allow-empty', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(arguments)
    if args.devices and 'all' in args.devices and args.devices != ['all']:
        parser.error('use --devices all by itself')
    if not args.timeout >= 1:
        parser.error('--timeout must be at least one second')
    args.shots = config_paths.state_dir() / 'goplus'
    args.dry_run = False
    return args


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('Cancelled', file=sys.stderr)
        raise SystemExit(130)
