"""Find the gyms holding this trainer's Pokémon and open each one's feeding screen.

The Research page's TODAY tab carries a "Pokémon in Gyms" card: one sprite per
defender with its name over a time-in-gym counter. Tapping a sprite opens that
gym from anywhere (a phone on a desk included), and tapping a defender in the
gym opens the feeding card. The feeding itself stays with the berry workers
(`scripts/berry.py`), which spend only ordinary berries and stop on their own
when Golden Razz or Silver Pinap would be next.

Measured on ph-1 (1316x2560) and the SE (750x1334 pixels), 3 Dec 2026:
  binoculars disc    ph-1 (0.920, 0.835-0.883)   SE (0.917, 0.806-0.855)
  defender sprite    about 5% of the height above its name
  feeding card       name at ~7%, "3d 6h 46m" at ~13% of the height
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from PIL import Image

from . import berry_android, gbl_vision
from .starter import OCRBox, Phone, StepFailed, find_box

# Inside the binoculars disc on both measured phones; then either edge.
BINOCULARS = [(0.918, 0.845), (0.918, 0.830), (0.918, 0.862)]
HEADER = "pokemon in gyms"
# Cards that follow "Pokémon in Gyms" on the TODAY tab.
NEXT_CARDS = ("pokemon at power spots", "streaks", "pokemon in showcases", "pokemon in hyper training")
TODAY_SCROLLS = 8
SPRITE_ABOVE_NAME = 0.05
# The gym-card counter: "3:06:45:33" (days first) or "4:22:41".
GYM_TIMER = re.compile(r"\d{1,2}(?::\d{2}){2,3}")
# The feeding card's counter under the defender's name: "3d 6h 46m", "4h 22m", "41m".
# OCR reads a leading zero as the letter: "Od 1h 54m" (ph-1, 3 Dec).
FEED_TIMER = re.compile(r"(?:[\dOo]+d\s*)?(?:[\dOo]+h\s*)?\d+m")
# Defenders stand in an arc around the middle of the gym floor.
# A gym with a raid egg or boss refuses every berry with this toast, which the
# berry workers cannot read: ph-1 tapped Example Gym for minutes on 3 Dec.
RAID_HELD = "raid boss has taken control"
# During a raid the gym list opens the defender's own page instead: "Raid in
# progress! Your Pokémon will return to the Gym once the raid is over."
RAID_PAGE = "raid in progress"
# The bobbing berry's column on the feeding card (ph-1 0.79, the SE 0.75).
PROBE_YS = (0.73, 0.76, 0.79, 0.82)
DEFENDER_POINTS = [(0.50, 0.63), (0.25, 0.64), (0.75, 0.64), (0.50, 0.70), (0.35, 0.58), (0.65, 0.58)]


@dataclass
class GymTile:
    name: str
    point: tuple[float, float]  # fractions of the screen, for this scroll position


def _norm(text: str) -> str:
    return gbl_vision.normalize(text)


def _tab_row(image: Image.Image, boxes: list[OCRBox]) -> tuple[OCRBox | None, OCRBox | None, OCRBox | None]:
    """TODAY / EVENTS / SPECIAL when they sit on one row near the top, else Nones."""
    special = find_box(boxes, "special", exact=True)
    if special is None or special.center_y >= .2 * image.height:
        return None, None, None
    def on_row(box):
        return box if box and abs(box.center_y - special.center_y) < .02 * image.height else None
    return (on_row(find_box(boxes, "today", exact=True)),
            on_row(find_box(boxes, "events", exact=True)), special)


def research_today(image: Image.Image, boxes: list[OCRBox]) -> bool:
    # The selected tab is white on a teal pill and OCR often drops it: on
    # oneplus (14 Dec) TODAY was never read, so EVENTS + SPECIAL also count.
    today, events, special = _tab_row(image, boxes)
    return bool(special and (today or events))


def gyms_header(boxes: list[OCRBox]) -> OCRBox | None:
    return next((b for b in boxes if _norm(b.text) == HEADER), None)


def gym_tiles(image: Image.Image, boxes: list[OCRBox]) -> list[GymTile] | None:
    """Defenders on the visible "Pokémon in Gyms" card, None when it is not on screen."""
    header = gyms_header(boxes)
    if header is None:
        return None
    w, h = image.size
    below = [b for b in boxes if b.center_y > header.center_y + .02 * h]
    end = min((b.center_y for b in below if _norm(b.text) in NEXT_CARDS), default=h)
    tiles = []
    for timer in below:
        if timer.center_y >= end or not GYM_TIMER.fullmatch(timer.text.strip()):
            continue
        name = min((b for b in below if b is not timer and b.center_y < timer.center_y
                    and timer.center_y - b.center_y < .045 * h
                    and abs(b.center_x - timer.center_x) < .08 * w),
                   key=lambda b: timer.center_y - b.center_y, default=None)
        if name is None:
            continue
        y = name.center_y - SPRITE_ABOVE_NAME * h
        tiles.append(GymTile(name.text.strip(), (timer.center_x / w, y / h)))
    tiles.sort(key=lambda t: (round(t.point[1], 2), t.point[0]))
    return tiles


def feeding_card(image: Image.Image, boxes: list[OCRBox]) -> bool:
    """A defender's feeding card: its name over the time it has held the gym."""
    h = image.height
    for timer in boxes:
        if (.09 * h < timer.center_y < .2 * h and FEED_TIMER.fullmatch(timer.text.strip())
                and any(b is not timer and .04 * h < b.center_y < timer.center_y
                        and abs(b.center_x - timer.center_x) < .15 * image.width for b in boxes)):
            return True
    return False


def raid_page(boxes: list[OCRBox]) -> bool:
    return RAID_PAGE in _norm(" ".join(b.text for b in boxes))


def picker_open(image: Image.Image) -> bool:
    rgba = image.convert("RGBA")
    return berry_android.picker_sheet_top(rgba.width, rgba.height, 0, rgba.tobytes()) is not None


async def open_today(phone: Phone) -> tuple[Image.Image, list[OCRBox]]:
    image, boxes = await phone.tap_first(BINOCULARS, research_today, "the Research page")
    # The page can reopen on SPECIAL or with the GO PASS tab in front.
    today, events, special = _tab_row(image, boxes)
    if today is not None:
        await phone.tap_box(today, image)
        await asyncio.sleep(1.0)
    elif events is not None and special is not None:
        # TODAY is unread but sits one tab-spacing left of EVENTS.
        x = events.center_x - (special.center_x - events.center_x)
        if x > 0:
            await phone.tap([int(x), int(events.center_y)], image)
            await asyncio.sleep(1.0)
    return await phone.read()


async def survey(phone: Phone) -> list[GymTile]:
    """Scroll the TODAY tab to "Pokémon in Gyms" and read its defenders (empty: none)."""
    image, boxes = await open_today(phone)
    last = None
    seen_header = False
    for _ in range(TODAY_SCROLLS):
        tiles = gym_tiles(image, boxes)
        header = gyms_header(boxes)
        seen_header = seen_header or header is not None
        if tiles:
            return tiles
        if tiles is not None and header.center_y < .55 * image.height:
            return []  # the card is up with nothing under its title
        if not seen_header and any(_norm(b.text) in NEXT_CARDS for b in boxes
                                   if b.center_y < .5 * image.height):
            return []  # the card only appears while a Pokémon holds a gym
        screen = " ".join(b.text for b in boxes)
        if screen == last:
            break  # the foot of the page
        last = screen
        w, h = image.size
        # Short steps: on 3 Dec a 35% scroll carried ph-1's card from 64% of
        # the height clean off the top between two reads.
        await phone.swipe([w // 2, int(h * .72)], [w // 2, int(h * .52)], image, 0.8, scroll=True)
        await asyncio.sleep(1.0)
        image, boxes = await phone.read()
    raise StepFailed(f"could not read the Pokémon in Gyms card on the TODAY tab "
                     f"(screen saved: {phone.save(image, 'no-gym-card')})")


@dataclass
class OpenedGym:
    name: str
    raid_held: bool = False


async def raid_holds_gym(phone: Phone) -> bool:
    """Offer one berry and read the answer. A raid gym says so in a toast for ~2s.

    Otherwise the probe is simply the first berry fed (or none, on a full defender).
    """
    image = await phone.look()
    for fy in PROBE_YS:
        await phone.tap([image.width // 2, int(fy * image.height)], image)
    for _ in range(4):
        image, boxes = await phone.read()
        if RAID_HELD in _norm(" ".join(b.text for b in boxes)):
            return True
        await asyncio.sleep(0.4)
    return False


async def open_gym(phone: Phone, index: int) -> OpenedGym | None:
    """Open the index-th listed gym's feeding card and check that it can be fed."""
    tiles = await survey(phone)
    if index >= len(tiles):
        return None
    tile = tiles[index]
    image = await phone.look()
    await phone.tap([int(tile.point[0] * image.width), int(tile.point[1] * image.height)], image)
    ok, image, boxes = await phone.settle(
        lambda i, b: feeding_card(i, b) or raid_page(b) or not research_today(i, b), timeout=8)
    if not raid_page(boxes) and not feeding_card(image, boxes):
        # The gym view can fly in ahead of a defender's page.
        _, image, boxes = await phone.settle(lambda i, b: feeding_card(i, b) or raid_page(b), timeout=3)
    if raid_page(boxes):
        return OpenedGym(tile.name, raid_held=True)
    if feeding_card(image, boxes):
        return OpenedGym(tile.name, await raid_holds_gym(phone))
    await asyncio.sleep(1.5)  # the gym flies in
    for fx, fy in DEFENDER_POINTS:
        image = await phone.look()
        await phone.tap([int(fx * image.width), int(fy * image.height)], image)
        ok, image, boxes = await phone.settle(feeding_card, timeout=5)
        if ok:
            return OpenedGym(tile.name, await raid_holds_gym(phone))
    raise StepFailed(f"{tile.name}'s gym opened but no defender's feeding card did "
                     f"(screen saved: {phone.save(image, 'no-feeding-card')})")


async def leave_gym(phone: Phone) -> None:
    """Back to the map without letting a close tap land on an open berry picker."""
    image, boxes = await phone.read()
    # White Research cards read as a sheet too. The picker only rises over a
    # feeding card, whose name and timer stay visible above it.
    if feeding_card(image, boxes) and picker_open(image):
        if phone.ios:
            await phone.tap([image.width // 2, int(image.height * .25)], image)
        else:
            await asyncio.to_thread(phone.target._adb, "shell", "input keyevent 4")
        await asyncio.sleep(1.5)
        image, boxes = await phone.read()
        if feeding_card(image, boxes) and picker_open(image):
            raise StepFailed(f"the berry picker stayed open; leaving the phone as it is "
                             f"(screen saved: {phone.save(image, 'picker-open')})")
    await phone.go_home()
