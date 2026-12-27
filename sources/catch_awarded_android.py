#!/usr/bin/env python3
"""Work the awarded-Pokemon queue: START ENCOUNTER, throw, repeat.  Reached through `catch.py`."""

from __future__ import annotations

import argparse
import asyncio
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from . import config_paths, excellent_throw_android, gbl_vision, legendary_pokemon

# The award card's own words.  The headline says the card is up at all; the
# count line is the only place the queue length is written, and reading it is
# what ends a run -- a number typed at the command line only ever guesses.
HEADLINE = "a pokemon has appeared"
START_LABEL = "start encounter"
# LATER puts the whole queue away until the game offers it again, so it is read
# but never pressed.  Nothing in this file taps a label it did not match.
LATER_LABEL = "later"
REMAINING = re.compile(r"\byou have (\d+) pokemon left to catch\b")

# Text on this card is large -- the headline is 5% of the height -- so the read
# is made on a downscaled copy.  Vision scored every line on the compact Android handset's card
# 1.00 at 315px wide, and a foldable's full 1224x2992 frame is fifteen times
# the pixels for the same five words.
OCR_WIDTH = 480
OCR_CONFIDENCE = 0.5
# The card slides in; a tap sent during the slide lands on nothing.
CARD_SETTLE = 1.4
CARD_POLL = 0.9
# How long the card is given before anything is pressed to bring it out.
CARD_FIRST_WAIT = 8.0
# The encounter's name plate, and how many looks it gets before the first
# throw.  The plate rides with the Pokemon and can be missed on one frame, but
# every look is an OCR pass in front of a waiting throw.
PLATE = re.compile(r"\bcp ?\d+\b")
# When a Pokemon drifts to the right edge, the digits after "CP" clip off the
# frame (`Munna / CP`), leaving only "CP" near the right margin.
CLIPPED_PLATE = re.compile(r"(?:^|\s)cp$")
CLIPPED_RIGHT_MARGIN = 0.85
PLATE_READS = 3
PLATE_POLL = 0.6
ENCOUNTER_OPEN_READS = 3


class AwardQueueError(RuntimeError):
    pass


# The loops in this module and in claim_research_android are written against an
# Android phone, and an iPhone joins them through `catch_ios.IOSCatchPhone`.
# These are the only places the two platforms differ; everything else -- tap,
# input_swipe, label, viewport -- the iPhone answers the same way, in the pixels
# of its own screenshot.


def is_ios(device: Any) -> bool:
    return getattr(device, "platform", "android") == "ios"


async def capture_frame(device: Any) -> tuple[Image.Image, float]:
    if is_ios(device):
        return await device.capture_frame()
    return await excellent_throw_android.capture_frame(device)


def ball_visible(device: Any, image: Image.Image) -> bool:
    """Whether the encounter ball is on this frame."""
    if is_ios(device):
        return device.ball_visible(image)
    view = excellent_throw_android.analysis_view(device.viewport)
    return (
        excellent_throw_android.excellent_throw_ios.locate_throw_ball(
            image, view.viewport
        )
        is not None
    )


async def clear_catch_screens(device: Any, artifact_dir: Path) -> None:
    if is_ios(device):
        await device.clear_catch_screens(artifact_dir)
        return
    await excellent_throw_android.clear_catch_screens(device, artifact_dir)


async def throw_once(device: Any, **options: Any) -> bool:
    """One ball, with `excellent_throw_android.run_once`'s contract on both.

    True when the encounter ended; NoEncounterError when none ever loaded.
    """
    if is_ios(device):
        return await device.run_once(**options)
    return await excellent_throw_android.run_once(device, **options)


@dataclass(frozen=True)
class AwardCard:
    """The award dialog as this loop needs it: how many are left, and where to press."""

    remaining: int | None
    start_point: list[int]


def card_from_frame(image: Image.Image) -> AwardCard | None:
    """Read the award card out of one frame, or None when it is not up.

    Deliberately strict.  START ENCOUNTER alone is not enough to press: the
    button is only pressed when the card that owns it is also legible, either
    by its headline or by its count line.
    """
    scale = 1.0
    source = image
    if image.width > OCR_WIDTH:
        scale = image.width / OCR_WIDTH
        source = image.resize((OCR_WIDTH, max(1, round(image.height / scale))))
    try:
        boxes = gbl_vision.recognize(source)
    except gbl_vision.VisionOCRError:
        return None

    start_box = next(
        (
            box
            for box in boxes
            if box.confidence >= OCR_CONFIDENCE
            and gbl_vision.normalize(box.text) == START_LABEL
        ),
        None,
    )
    if start_box is None:
        return None

    seen = gbl_vision.labels(boxes, OCR_CONFIDENCE)
    remaining = next(
        (int(match.group(1)) for match in map(REMAINING.search, seen) if match), None
    )
    if HEADLINE not in seen and remaining is None:
        return None
    return AwardCard(
        remaining=remaining,
        start_point=[round(start_box.center_x * scale), round(start_box.center_y * scale)],
    )


async def read_award_card(device: excellent_throw_android.AndroidDevice) -> AwardCard | None:
    image, _ts = await capture_frame(device)
    return await asyncio.to_thread(card_from_frame, image)


async def wait_for_award_card(
    device: excellent_throw_android.AndroidDevice, timeout: float
) -> AwardCard | None:
    """Poll for the next card.  The game raises it on its own after a catch."""
    deadline = time.monotonic() + timeout
    while True:
        card = await read_award_card(device)
        if card is not None:
            return card
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(CARD_POLL)


async def next_award_card(
    device: excellent_throw_android.AndroidDevice,
    args: argparse.Namespace,
    artifact_dir: Path,
    patience: float = 0.0,
) -> AwardCard | None:
    """Wait for the next card, clearing what a catch left up if it does not come.

    `clear_catch_screens` presses the XP card and then the caught Pokemon's
    page, and it stops at the first frame that is neither -- which is right
    when the map is back, and wrong while the page is still sliding in.  The
    the compact Android handset took a Meowth on 10 Sep 2026, dismissed the XP card into that gap and
    was left standing on the Pokemon's page: no card ever came, and the phone
    sat there with twelve awards still queued.  So a card that does not arrive
    is treated as a screen still standing in front of it, once, before the
    wait is called finished.

    `patience` is how long a run that has already worked cards keeps looking.
    The card does not always come straight back: on 5 Oct 2026 android-three was given
    up on with four still queued, and the android-two after its ninth with a set of
    sixteen on its way, both by a 38-second wait while the card was still to
    come.  An open encounter ends the wait early, so the caller can throw.
    """
    started = time.monotonic()
    card = await wait_for_award_card(device, min(args.card_wait, CARD_FIRST_WAIT))
    if card is not None or args.dry_run:
        return card
    print(f"[{device.label}] No card yet; clearing anything left over from the catch")
    await clear_catch_screens(device, artifact_dir)
    deadline = started + max(args.card_wait, patience)
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        card = await wait_for_award_card(device, min(args.card_wait, remaining))
        waited = time.monotonic() - started
        if card is not None:
            if waited > args.card_wait:
                print(f"[{device.label}] Award card came back after {waited:.0f}s")
            return card
        if time.monotonic() >= deadline:
            image, _ts = await capture_frame(device)
            image.save(artifact_dir / "no-card.jpg", "JPEG", quality=72)
            return None
        print(
            f"[{device.label}] Still no award card after {waited:.0f}s; "
            f"waiting up to {patience:.0f}s for the next one"
        )
        await clear_catch_screens(device, artifact_dir)
        await close_item_sheet(device)
        if await encounter_open(device):
            return None


def _bright_upper_page(
    width: int, height: int, data: bytes, light_floor: int, row_hits: int
) -> bool:
    """Whether the upper 40% of the frame is bright white (a menu page, not an encounter)."""
    step_y = max(1, height // 100)
    light_rows = 0
    for y in range(height * 5 // 100, height * 40 // 100, step_y):
        hits = 0
        for step in range(20):
            x = width * (10 + step * 4) // 100
            idx = (y * width + x) * 4
            if data[idx] > light_floor and data[idx + 1] > light_floor and data[idx + 2] > light_floor:
                hits += 1
        if hits >= row_hits:
            light_rows += 1
            if light_rows >= 4:
                return True
    return False


async def close_item_sheet(device: excellent_throw_android.AndroidDevice) -> bool:
    """Put away a berry or ball chooser standing over an encounter.

    A sheet hides the ball, so `encounter_open` reads the phone as having
    nothing to throw at and the run calls the queue finished with the Pokemon
    still on screen behind it -- the compact Android handset did exactly that on 10 Sep 2026 with
    nine awards left.  Tapped away above the sheet, never with BACK, which
    leaves the encounter rather than the sheet.
    """
    image, _ts = await capture_frame(device)
    from . import berry_android

    from . import trade_android

    rgba = image.convert("RGBA")
    data = rgba.tobytes()
    if berry_android.picker_sheet_top(rgba.width, rgba.height, 0, data) is None:
        return False
    # The size record card's bright panel reads as a sheet too, and the tap
    # that puts a sheet away would land on the caught Pokemon's name.
    if trade_android.has_record_card(rgba.width, rgba.height, 0, data):
        return False
    # A full-page white menu (such as the GO Pass or research list) is bright
    # across the upper half too; a real berry/ball sheet sits over an encounter.
    if _bright_upper_page(
        rgba.width,
        rgba.height,
        data,
        berry_android.PICKER_SHEET_LIGHT,
        berry_android.PICKER_SHEET_HITS,
    ):
        return False
    print(f"[{device.label}] An item sheet is up; putting it away")
    await device.tap(
        [round(device.viewport[0] * 0.50), round(device.viewport[1] * 0.45)]
    )
    await asyncio.sleep(CARD_SETTLE)
    return True


async def encounter_open(device: excellent_throw_android.AndroidDevice) -> bool:
    """Whether something throwable is on screen in the next few reads.

    Any one sighting is enough; the encounter wait that follows agrees its own
    reads.  One read was not: on 6 Oct 2026 android-three's Latios broke out after the
    result window closed, the card wait saw its Ultra Ball, and the single
    re-check missed it and called a queue with a legendary in it finished.
    """
    for look in range(ENCOUNTER_OPEN_READS):
        if look:
            await asyncio.sleep(PLATE_POLL)
        image, _ts = await capture_frame(device)
        if ball_visible(device, image):
            return True
    return False


async def read_legendary(device: Any, reads: int) -> tuple[bool, str | None]:
    """(whether the name plate was read, the legendary it names if any)."""
    named, legendary, _plate = await read_plate(device, reads)
    return named, legendary


def _plate_box(boxes: list[Any], frame_width: int | None = None) -> Any | None:
    cp_box = next(
        (
            box
            for box in boxes
            if box.confidence >= OCR_CONFIDENCE
            and gbl_vision.encounter_plate_text(box.text)
        ),
        None,
    )
    if cp_box is not None or frame_width is None or frame_width <= 0:
        return cp_box
    return next(
        (
            box
            for box in boxes
            if box.confidence >= OCR_CONFIDENCE
            and CLIPPED_PLATE.search(gbl_vision.normalize(box.text))
            and (getattr(box, "x", 0) + getattr(box, "width", 0)) >= frame_width * CLIPPED_RIGHT_MARGIN
        ),
        None,
    )


def plate_point(boxes: list[Any], scale: float, frame_width: int | None = None) -> tuple[int, int] | None:
    """Middle of the name plate, in full-frame pixels, or None.

    The plate sits just above the Pokemon and follows it across the screen, so
    its middle is where the Pokemon is standing.  The plate is read as one box
    or as the name and "CP 343" apart, so every box on the CP box's line counts.
    """
    cp_box = _plate_box(boxes, frame_width)
    if cp_box is None:
        return None
    cp_center_y = getattr(cp_box, "center_y", getattr(cp_box, "cy", 0))
    cp_height = getattr(cp_box, "height", 1)
    line = [
        box
        for box in boxes
        if box.confidence >= OCR_CONFIDENCE
        and abs(getattr(box, "center_y", getattr(box, "cy", 0)) - cp_center_y) <= max(cp_height, 1)
    ]
    left = min((getattr(box, "x", 0) for box in line), default=0)
    right = max((getattr(box, "x", 0) + getattr(box, "width", 0) for box in line), default=0)
    return round((left + right) / 2 * scale), round(cp_center_y * scale)


async def read_plate(
    device: Any, reads: int
) -> tuple[bool, str | None, tuple[int, int] | None]:
    """(whether the name plate was read, the legendary it names, where it is).

    Every box, not just the plate's: the plate is sometimes read as "CP 2056"
    alone, with the name as a box of its own.
    """
    for look in range(reads):
        if look:
            await asyncio.sleep(PLATE_POLL)
        image, _ts = await capture_frame(device)
        source = image
        scale = 1.0
        if image.width > OCR_WIDTH:
            scale = image.width / OCR_WIDTH
            source = image.resize(
                (OCR_WIDTH, max(1, round(image.height / scale)))
            )
        try:
            boxes = await asyncio.to_thread(gbl_vision.recognize, source)
        except gbl_vision.VisionOCRError:
            continue
        if _plate_box(boxes, source.width) is not None:
            texts = [box.text for box in boxes if box.confidence >= OCR_CONFIDENCE]
            return True, legendary_pokemon.legendary_named(texts), plate_point(boxes, scale, source.width)
    return False, None, None


# Each miss at the same Pokemon lengthens the flick by this much, up to
# REACH_STEPS steps, then starts again from the proven length.  The user saw
# every ball fall short of a Metang on the tall Android handset on 3 Nov 2026: the proven
# length is right for most Pokemon but not for one standing further back.
REACH_STEPS = 5


def throw_reach(misses: int, reach_step: float = excellent_throw_android.DEFAULT_THROW_AIM.reach_step) -> float:
    return 1.0 + reach_step * (misses % REACH_STEPS)


async def catch_one(
    device: excellent_throw_android.AndroidDevice,
    args: argparse.Namespace,
    artifact_dir: Path,
    lone_ball_reading: bool = False,
    default_berry: str = "nanab",
) -> bool:
    """Throw until this encounter is over.  True when it ended.

    One award encounter is not one ball.  `run_once` reports whether the ball
    stayed gone, and a Pokemon that broke out has to be thrown at again from
    the same encounter -- with no second Nanab, while Pinap and Silver Pinap
    are re-fed after a break-out so the catch keeps its candy bonus.

    `lone_ball_reading` is passed straight through to the throw: it says the
    caller has already established that a Pokemon is on the screen, so one
    clean sight of the ball is enough to throw at.
    """
    fresh_encounter = args.nanab
    berry = getattr(args, "berry", None) or default_berry
    throw_aim = getattr(device, "throw_aim", excellent_throw_android.DEFAULT_THROW_AIM)
    named = False
    misses = 0
    for attempt in range(1, args.throws + 1):
        throw_dir = artifact_dir / f"throw-{attempt:02d}"
        throw_dir.mkdir(parents=True, exist_ok=True)
        # The plate is read before every throw, not just the first: it says
        # where the Pokemon is standing now.  the compact Android handset threw twelve balls straight
        # up the middle on 3 Nov 2026 at a Tympole standing at the left edge.
        plate_named, legendary, plate = await read_plate(
            device, PLATE_READS if attempt == 1 else 1
        )
        if not named:
            named = plate_named
            if legendary is not None and not legendary_pokemon.premium_berry_worthy(legendary):
                print(f"[{device.label}] {legendary} is a Mystery Box spawn; no premium berry")
            elif legendary is not None and not args.nanab:
                # --no-nanab means no berry at all, so the picker never opens
                # over an encounter the player may be working by hand.
                print(f"[{device.label}] {legendary} is legendary; no berry (--no-nanab)")
            elif legendary is not None:
                print(
                    f"[{device.label}] {legendary} is legendary; "
                    "Silver Pinap and an Ultra Ball for every throw"
                )
                berry = "silver"
        async def fresh_plate() -> tuple[int, int] | None:
            return (await read_plate(device, 1))[2]

        # The same aim on both platforms: the plate's position, read again
        # just before the throw, and a longer flick after every miss.
        aim = {
            "plate": plate,
            "plate_reader": fresh_plate,
            "reach": throw_reach(misses, throw_aim.reach_step),
        }
        try:
            ended = await throw_once(
                device,
                **aim,
                wait_seconds=args.wait,
                artifact_dir=throw_dir,
                dry_run=False,
                # Pinap and Silver Pinap are spent by the throw they rode on,
                # so a Pokemon that breaks out is fed another before the next.
                use_nanab=args.nanab and (fresh_encounter or berry in {"silver", "pinap"}),
                ring_hold=args.ring_hold,
                lone_ball_reading=lone_ball_reading,
                berry=berry,
            )
        except excellent_throw_android.NoEncounterError as exc:
            if attempt == 1:
                # The encounter never loaded, so there is nothing to throw at
                # and nothing was spent.  The caller re-reads the card.
                print(f"[{device.label}] {exc}")
                return False
            # Later, an empty screen means the opposite: the previous throw
            # did land, `wait_for_throw_result` mistook the resolution for a
            # break-out, and the encounter is already over.  Clear what the
            # catch left standing so the next card can come up.
            print(f"[{device.label}] Encounter already over after throw {attempt - 1}")
            await clear_catch_screens(device, throw_dir)
            return True
        except excellent_throw_android.AndroidExcellentThrowError as exc:
            print(f"[{device.label}] Throw {attempt} skipped: {exc}")
            await asyncio.sleep(0.8)
            continue
        fresh_encounter = False
        misses += 1
        if ended:
            return True
    print(f"[{device.label}] Encounter still open after {args.throws} throws")
    return False


async def run_device(
    device: excellent_throw_android.AndroidDevice, args: argparse.Namespace
) -> int:
    base = args.artifacts / device.label
    base.mkdir(parents=True, exist_ok=True)
    caught = 0
    failures = 0
    for cycle in range(1, args.max_cards + 1):
        if args.count is not None and caught >= args.count:
            break
        cycle_dir = base / f"award-{cycle:02d}"
        cycle_dir.mkdir(parents=True, exist_ok=True)
        # The first card is the one the phone was parked on; after it, a slow
        # card is the queue taking its time, not the queue finished.
        patience = args.queue_wait if cycle > 1 else 0.0
        card = await next_award_card(device, args, cycle_dir, patience)
        if card is None:
            if args.dry_run:
                print(f"[{device.label}] Dry-run: no award card in view")
                return 0
            # An encounter already open is the queue's own: this workflow is
            # run against a phone parked on the award card, and one left
            # standing over a Pokemon is one a previous attempt opened and
            # could not finish.  Throwing at it is how the run picks itself up.
            await close_item_sheet(device)
            if await encounter_open(device):
                print(f"[{device.label}] No card, but an encounter is open; throwing at it")
                if await catch_one(device, args, cycle_dir):
                    caught += 1
                    failures = 0
                    continue
                failures += 1
                await clear_catch_screens(device, cycle_dir)
                if failures >= args.max_failures:
                    print(
                        f"[{device.label}] Gave up after {failures} encounters in a row "
                        f"that did not finish; {caught} caught"
                    )
                    return 1
                print(f"[{device.label}] Retrying (failure {failures} of {args.max_failures})")
                continue
            print(
                f"[{device.label}] No award card within "
                f"{max(args.card_wait, patience):g}s; queue finished after {caught} caught"
            )
            return 0
        left = "an unread number of" if card.remaining is None else card.remaining
        print(f"[{device.label}] Award card {cycle}: {left} Pokemon left to catch")
        if card.remaining == 0:
            print(f"[{device.label}] Queue empty; {caught} caught")
            return 0
        if args.dry_run:
            print(
                f"[{device.label}] Dry-run: START ENCOUNTER sits at "
                f"{card.start_point}; no touch sent"
            )
            return 0

        await device.tap(card.start_point)
        await asyncio.sleep(CARD_SETTLE)
        if await catch_one(device, args, cycle_dir):
            caught += 1
            failures = 0
            print(f"[{device.label}] Encounter {cycle} finished; {caught} caught")
            continue

        # A card still on screen means START ENCOUNTER never took, which is
        # free to retry.  Anything else is a phone left somewhere this loop
        # does not understand, and pressing on would only press blind.
        failures += 1
        await clear_catch_screens(device, cycle_dir)
        if failures >= args.max_failures:
            print(
                f"[{device.label}] Gave up after {failures} encounters in a row "
                f"that did not finish; {caught} caught"
            )
            return 1
        print(f"[{device.label}] Retrying (failure {failures} of {args.max_failures})")
    print(f"[{device.label}] Done: {caught} caught")
    return 0


def _resolve_selection(values: list[str] | None) -> list[str] | None:
    """Accept fleet device names as well as raw serials.

    A name is only translated when the private registry names it; anything
    else is passed through as the serial the operator typed.
    """
    if not values:
        return None
    selected = [value for value in values if value.strip() and value != "all"]
    if not selected:
        return None
    try:
        from . import pokemon_fleet

        fleet = pokemon_fleet.load_fleet(
            config_paths.default_config("pokemon-fleet.yaml")
        )
        serials = {
            name: spec.identifier
            for name, spec in fleet.devices.items()
            if spec.platform == "android" and spec.identifier
        }
    except Exception:
        serials = {}
    return [serials.get(value, value) for value in selected]


def _apply_fleet_labels(devices: list[excellent_throw_android.AndroidDevice]) -> None:
    """Log under the operator's own names when the registry supplies them."""
    try:
        from . import pokemon_fleet

        fleet = pokemon_fleet.load_fleet(
            config_paths.default_config("pokemon-fleet.yaml")
        )
        names = {
            spec.identifier: name
            for name, spec in fleet.devices.items()
            if spec.platform == "android" and spec.identifier
        }
    except Exception:
        return
    for device in devices:
        device.label = names.get(device.serial, device.label)


def parse_args(arguments: list[str] | None = None) -> argparse.Namespace:
    """The merged `catch.py` options; this loop reads its share of them."""
    from . import catch_rewards

    return catch_rewards.parse_args(arguments)
