"""Finish the Research page's power-up tasks with the best raid attackers, then claim them.

For each phone:
1. Read the TODAY tab's tasks: "Power up Pokémon 8 times", "Power up
   Water-type Pokémon 10 times" and so on, with each one's progress from its bar.
2. Plan the fewest power-ups that finish them all. Every power-up counts toward
   every generic task, and a dual-type Pokémon counts toward both of its types:
   Water ×10 plus "Power up 8" is ten power-ups of one Water type, and Dragon ×5
   plus Water ×5 is five of a Water/Dragon if the account has a good one.
3. Pick who gets the candy from the account's raid scan (`raidspend.py --scan`)
   and plan (`raid_plan`): owned individuals of the needed type, ranked by how
   strong a raid attacker they become, never past level 40 (Candy XL) and only
   with the candy the scan saw.
4. Power each one up one level at a time: the individual is found by its
   species and exact CP, every dialog is read before it is confirmed, and the
   CP has to rise each time. Candy XL is never spent; a dialog or page that
   shows otherwise stops that Pokémon.
5. Read the tasks again and hand the phone to the research claimer
   (`catch.py --mode research`), which presses CLAIM and catches any encounter.

Only power-up tasks are worked; other tasks are left alone.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from PIL import Image

from . import (
    clear_pokemon,
    config_paths,
    fleet_entrypoint,
    gbl_vision,
    gym_feed,
    meltan_box,
    pokemon_fleet,
    raid_gamedata,
    raid_inventory,
    raid_plan,
    raid_scan,
    remote_target,
    special_trade,
    starter,
)
from .gbl_vision import OCRBox
from .starter import encounter_screen

SHOTS = config_paths.state_dir() / "research-powerup"
find_box = starter.find_box
StepFailed = starter.StepFailed
MAX_LEVEL = 40.0          # Candy XL starts above this
TODAY_PAGES = 5
CLAIM_PASSES = 60         # presses in one --claim-all visit; a bound on a loop, not a quota (15 left some on two phones, 22 Dec 2026)
# A task's bar: empty track and filled part, as drawn on every measured phone.
BAR_EMPTY = (209, 228, 220)
BAR_FILL = (22, 231, 216)
TYPES = {t.lower(): t for t in raid_gamedata.TYPES}
TASK = re.compile(r"power up\s+(?:([a-z]+)\s*-?\s*ty\w*\s+)?.*?(\d+)\s*time")


def log(message: str) -> None:
    print(f"[research] {message}", flush=True)


# --- reading the tasks -----------------------------------------------------------------

@dataclass(frozen=True)
class Task:
    kind: str | None      # an attacking type ("Water"), or None for any Pokémon
    total: int
    done: int

    @property
    def left(self) -> int:
        return max(0, self.total - self.done)

    def describe(self) -> str:
        return f"{self.kind + '-type ' if self.kind else ''}×{self.total} ({self.done} done)"


def _near(pixel, colour, tolerance=20) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(pixel[:3], colour))


def bar_progress(image: Image.Image, below: float, total: int) -> int:
    """Progress from the bar under a task title (pixel row `below` on): filled share × total."""
    w, h = image.size
    rgb = image.convert("RGB")
    xs = range(int(.05 * w), int(.75 * w), max(1, w // 300))
    for y in range(int(below), min(h, int(below + .07 * h))):
        empty = fill = 0
        for x in xs:
            p = rgb.getpixel((x, y))
            if _near(p, BAR_EMPTY):
                empty += 1
            elif _near(p, BAR_FILL, 30):
                fill += 1
        if empty + fill >= .4 * len(xs):
            return min(total, round(fill / (empty + fill) * total))
    return 0


def page_tasks(image: Image.Image, boxes: Sequence[OCRBox]) -> list[Task]:
    """Power-up tasks on one screen of the TODAY tab."""
    w, h = image.size
    ordered = sorted(boxes, key=lambda b: (b.center_y, b.center_x))
    out = []
    for i, first in enumerate(ordered):
        if not gbl_vision.normalize(first.text).startswith("power up"):
            continue
        group = [first] + [b for b in ordered if b is not first and abs(b.center_y - first.center_y) < .012 * h
                           and b.center_x > first.center_x]
        for nxt in ordered[i + 1:]:
            if nxt in group or nxt.center_y <= first.center_y + .012 * h:
                continue
            if nxt.center_y - max(g.center_y for g in group) > .045 * h:
                break
            text = gbl_vision.normalize(nxt.text)
            if text.startswith("power up"):
                break
            if nxt.x < first.x + .06 * w or text.startswith("time") or "mon" in text:
                group.append(nxt)
        joined = " ".join(gbl_vision.normalize(b.text) for b in sorted(group, key=lambda b: (round(b.center_y / (.012 * h)), b.x)))
        match = TASK.search(joined)
        if not match:
            continue
        kind = TYPES.get(match.group(1) or "") if match.group(1) else None
        if match.group(1) and kind is None and match.group(1) not in ("pokemon", "pok"):
            continue  # "Power up a Pokémon to …": not a count task
        total = int(match.group(2))
        bottom = max(g.y + g.height for g in group)
        out.append(Task(kind, total, bar_progress(image, bottom, total)))
    return out


def on_research(image: Image.Image, boxes: Sequence[OCRBox]) -> bool:
    """The Research page, even when OCR misses the white TODAY on its teal pill (oneplus, 5 Dec)."""
    top = [b for b in boxes if b.center_y < .2 * image.height]
    return (find_box(top, "research", exact=True) is not None and find_box(top, "special", exact=True) is not None)


async def _today_tab(phone, image, boxes):
    today = find_box(boxes, "today", exact=True)
    events = next((b for b in boxes if gbl_vision.normalize(b.text).endswith("events")
                   and b.center_y < .2 * image.height), None)
    special = find_box(boxes, "special", exact=True)
    if today is not None:
        await phone.tap_box(today, image)
    elif events is not None and special is not None:
        # The pills are evenly spaced: TODAY is as far left of EVENTS as SPECIAL is right of it.
        await phone.tap([2 * events.center_x - special.center_x, events.center_y], image)
    else:
        return image, boxes
    await asyncio.sleep(1.0)
    return await phone.read()


async def open_research(phone):
    """The TODAY tab of the Research page; a second try starts from the map."""
    for attempt in range(2):
        try:
            return await gym_feed.open_today(phone)
        except StepFailed:
            image, boxes = await phone.read()
            if on_research(image, boxes):
                return await _today_tab(phone, image, boxes)
            if attempt:
                raise
            await close_dialog(phone)
            await phone.go_home()


# A finished card becomes a CLAIM REWARD pill in its card's colour: field research
# orange, bonus green, event gold, timed research blue (5 Dec 2026). Which pills are
# the power-ups' own is told by counting each colour before and after: the SE's
# "Power up Pokémon 7 times" was a field task and paid out in orange, alongside an
# orange pill that was there before.
PILL_COLOURS = {"orange": (254, 177, 84), "gold": (214, 168, 29),
                "green": (150, 216, 148), "blue": (10, 105, 192)}


def pill_colour(image: Image.Image, b: OCRBox) -> str:
    pixel = image.convert("RGB").getpixel((int(.1 * image.width), int(b.center_y)))
    name, ref = min(PILL_COLOURS.items(), key=lambda kv: sum((a - c) ** 2 for a, c in zip(pixel, kv[1])))
    return name if sum((a - c) ** 2 for a, c in zip(pixel, ref)) < 70 ** 2 else "other"


def claimable(image: Image.Image, boxes: Sequence[OCRBox]) -> list[tuple[OCRBox, str]]:
    """The finished task cards, without the saved stack.

    The top orange pill is not a task: it is the stack of research encounters
    the owner saves up, and pressing it spends one each time and fills storage
    (user, 22 Dec 2026, watching it empty the SE's).  Only the cards below it
    are claims.  With no stack on show an orange task on top waits: safe.
    """
    found = sorted(pills(image, boxes), key=lambda pill: pill[0].center_y)
    top = next((i for i, (_box, colour) in enumerate(found) if colour == "orange"), None)
    return [pill for i, pill in enumerate(found) if i != top]


def breakthrough(boxes: Sequence[OCRBox]) -> OCRBox | None:
    """The 7-day Research Breakthrough's CLAIM REWARD, right under "Field Research completed!".

    While it waits the game refuses every other reward ("You must claim your Research
    Breakthrough first!", the SE, 5 Dec), so it is claimed before the power-up pills.
    """
    title = next((b for b in boxes if "field research completed" in gbl_vision.normalize(b.text)), None)
    if title is None:
        return None
    below = [b for b in boxes if gbl_vision.normalize(b.text) == "claim reward" and 0 < b.center_y - title.center_y < 120]
    return min(below, key=lambda b: b.center_y - title.center_y, default=None)


def pills(image: Image.Image, boxes: Sequence[OCRBox]) -> list[tuple[OCRBox, str]]:
    """CLAIM REWARD pills on screen with their colour, the Research Breakthrough's left out."""
    bt = breakthrough(boxes)
    return [(b, pill_colour(image, b)) for b in boxes
            if gbl_vision.normalize(b.text) == "claim reward" and b.center_y > .2 * image.height and b is not bt]


async def read_tasks(phone) -> tuple[list[Task], Counter]:
    """Every power-up task on the TODAY tab, read down to DAILY ACTIVITIES, and its claim pills by colour."""
    image, boxes = await open_research(phone)
    found: dict[tuple[str | None, int], Task] = {}
    seen: Counter = Counter()
    for _ in range(TODAY_PAGES):
        # Per colour, the most on any one screen: the list is rarely longer than two.
        seen |= Counter(colour for _b, colour in pills(image, boxes))
        for task in page_tasks(image, boxes):
            key = (task.kind, task.total)
            # The same card read twice keeps its lower progress: never undercount the work.
            if key not in found or task.done < found[key].done:
                found[key] = task
        end = next((b for b in boxes if "daily activities" in gbl_vision.normalize(b.text)), None)
        if end is not None and end.center_y < .6 * image.height:
            break
        await phone.swipe([image.width // 2, int(image.height * .75)],
                          [image.width // 2, int(image.height * .4)], image, scroll=True)
        image, boxes = await phone.read()
    return list(found.values()), seen


# --- who gets the candy ----------------------------------------------------------------

def _cp_path() -> Path:
    return config_paths.state_dir() / "research-powerup-cps.json"


def _cp_map() -> dict:
    import json
    try:
        data = json.loads(_cp_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_cp(device: str, dex: int, old: int, new: int, steps: int = 1) -> None:
    """A powered-up individual's new CP, so a later run finds it from the older scan's CP."""
    import json
    if not device or old == new:
        return
    data = _cp_map()
    data.setdefault(device, {})[f"{dex}:{old}"] = [new, steps]
    path = _cp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(path)


def _follow(device: str, dex: int, cp: int) -> tuple[int, int]:
    """(CP now, power-ups since `cp`), following the recorded chain of power-ups."""
    seen, steps = _cp_map().get(device, {}), 0
    for _ in range(100):
        nxt = seen.get(f"{dex}:{cp}")
        if nxt is None:
            break
        new, k = (nxt, 1) if isinstance(nxt, int) else (int(nxt[0]), int(nxt[1]))
        cp, steps = new, steps + k
    return cp, steps


def current_cp(device: str, dex: int, cp: int) -> int:
    return _follow(device, dex, cp)[0]


@dataclass
class Candidate:
    dex: int
    cp: int
    name: str            # the attacker, e.g. "Mega Blastoise"
    species: str         # normalized grid label, e.g. "blastoise"
    types: frozenset[str]
    level: float         # highest level the scan allows
    candy: int
    score: float         # how strong a raid attacker it becomes, 0..1 of its type's best
    legendary: bool
    used: int = 0
    device: str = ""

    def room(self) -> int:
        return max(0, int((MAX_LEVEL - self.level) * 2)) - self.used

    def describe(self) -> str:
        return f"{self.name} CP {self.cp} ({'/'.join(sorted(self.types))}, L{self.level:g}, {self.score:.0%})"


def candidates(plan: raid_plan.AccountPlan, gd) -> list[Candidate]:
    best: dict[tuple[int, int], Candidate] = {}
    cps = _cp_map().get(plan.device, {})
    for tp in plan.types.values():
        for option in tp.options:
            if option.blocked:
                continue
            mon = option.owned
            dex, cp = int(mon.form["dex"]), int(mon.individual.cp)
            score = option.reach.er / tp.top.er
            current = best.get((dex, cp))
            if current is not None and current.score >= score:
                continue
            name = clear_pokemon.normalize_species_token(str(mon.individual.name or mon.scan.display or ""))
            level = float(mon.level_range[1])
            now = current_cp(plan.device, dex, cp) if cps else cp
            if now != cp:
                level += .5 * _steps(plan.device, dex, cp)  # powered since the scan
            best[(dex, cp)] = Candidate(
                dex, now, option.attacker.name, name, frozenset(mon.form.get("types") or ()),
                level, int(mon.scan.candy or 0), score,
                bool(mon.form.get("legendary")), device=plan.device)
    return list(best.values())


def _steps(device: str, dex: int, cp: int) -> int:
    return _follow(device, dex, cp)[1]


def _usable(c: Candidate, n: int, gd) -> bool:
    if c.room() < n:
        return False
    cost = _candy_for(gd, c, n)
    return cost is None or cost <= c.candy


def _candy_for(gd, c: Candidate, n: int) -> int | None:
    from . import raid_math
    try:
        start = c.level + c.used * .5
        return raid_math.cost_between(gd, c.dex, start, start + n * .5).candy
    except Exception:
        return None


def _rank(c: Candidate, n: int, gd) -> float:
    score = c.score
    cost = _candy_for(gd, c, n)
    if c.legendary and cost and cost > c.candy * .5:
        score -= .1  # scarce legendary candy: only when clearly better
    return score


@dataclass
class Step:
    who: Candidate
    times: int


def plan_steps(tasks: Sequence[Task], pool: Sequence[Candidate], gd) -> list[Step]:
    """The fewest power-ups that finish every task, the best attackers among plans that tie."""
    need = {}
    for t in tasks:
        if t.kind and t.left:
            need[t.kind] = max(need.get(t.kind, 0), t.left)
    generic = max((t.left for t in tasks if t.kind is None), default=0)
    if not need and not generic:
        return []
    plans: list[list[Step]] = []

    # One Pokémon carrying every typed task at once.
    if need:
        n = max(max(need.values()), generic)
        both = [c for c in pool if set(need) <= c.types and _usable(c, n, gd)]
        if both:
            plans.append([Step(max(both, key=lambda c: _rank(c, n, gd)), n)])

    # Type by type, a dual type taking two at once where it can.
    left = dict(need)
    steps: list[Step] = []
    used: dict[int, int] = {}
    ok = True
    while left:
        def covers(c):
            return [t for t in left if t in c.types]
        best = None
        for c in pool:
            kinds = covers(c)
            if not kinds:
                continue
            n = max(left[k] for k in kinds)
            saved = c.used
            c.used = saved + used.get(id(c), 0)
            fine = _usable(c, n, gd)
            rank = _rank(c, n, gd) if fine else None
            c.used = saved
            if fine and (best is None or (len(kinds), rank) > best[0]):
                best = ((len(kinds), rank), c, kinds, n)
        if best is None:
            ok = False
            break
        _, c, kinds, n = best
        steps.append(Step(c, n))
        used[id(c)] = used.get(id(c), 0) + n
        for k in kinds:
            del left[k]
    total = sum(s.times for s in steps)
    if ok and generic > total:
        extra = generic - total
        spare = [c for c in pool if _usable(c, extra + used.get(id(c), 0), gd)]
        if not spare:
            ok = False
        else:
            c = max(spare, key=lambda c: _rank(c, extra, gd))
            steps.append(Step(c, extra))
    if ok:
        plans.append(steps)
    if not plans:
        missing = ", ".join(sorted(need)) or "any type"
        raise StepFailed(f"no scanned Pokémon below level 40 with the candy for {missing}")
    return min(plans, key=lambda p: (sum(s.times for s in p), -sum(_rank(s.who, s.times, gd) for s in p)))


# --- powering up -----------------------------------------------------------------------

def page_cp(image: Image.Image, boxes: Sequence[OCRBox]) -> int | None:
    """The CP over the Pokémon. Artwork can cover the letters: "CF3433" (Palkia's wing, 5 Dec)."""
    for b in boxes:
        m = re.fullmatch(r"\s*(?:c\s*[a-z]?\s*)?(\d{2,5})\s*", b.text, re.I)
        if m and b.center_y < .14 * image.height and .2 * image.width < b.center_x < .8 * image.width:
            return int(m.group(1))
    return None


def xl_count(image: Image.Image, boxes: Sequence[OCRBox]) -> int | None:
    """The species' Candy XL on the detail page (the number over "... CANDY XL")."""
    label = next((b for b in boxes if "candy xl" in gbl_vision.normalize(b.text)), None)
    if label is None:
        return None
    above = [b for b in boxes if abs(b.center_x - label.center_x) < .15 * image.width
             and 0 < label.center_y - b.center_y < 3 * label.height
             and re.fullmatch(r"[\d,.]+", b.text.strip())]
    if not above:
        return None
    return int(re.sub(r"\D", "", min(above, key=lambda b: label.center_y - b.center_y).text) or 0)


def stardust(image: Image.Image, boxes: Sequence[OCRBox]) -> int | None:
    """The account's stardust on the detail page: the number over STARDUST. Never under artwork."""
    label = next((b for b in boxes if gbl_vision.normalize(b.text) == "stardust"), None)
    if label is None:
        return None
    above = [b for b in boxes if abs(b.center_x - label.center_x) < .2 * image.width
             and 0 < label.center_y - b.center_y < 3 * label.height and re.search(r"\d", b.text)]
    if not above:
        return None
    digits = re.sub(r"\D", "", min(above, key=lambda b: label.center_y - b.center_y).text)
    return int(digits) if digits else None


def preview_target(boxes: Sequence[OCRBox]) -> int | None:
    """The CP the dialog promises: "CP 3620 →3647" gives 3647."""
    for b in boxes:
        if "→" in b.text or "->" in b.text:
            numbers = re.findall(r"\d{2,5}", b.text)
            if len(numbers) >= 2:
                return int(numbers[-1])
    return None


# One power-up never costs more than this much stardust (15,000 at the top, shadow ×1.2).
MAX_DUST_STEP = 20000


def _detail_button(image, boxes) -> OCRBox | None:
    for b in boxes:
        text = gbl_vision.normalize(b.text)
        if ("power up" in text or "ower u" in text) and ":" not in b.text and .3 * image.height < b.center_y < .9 * image.height:
            return b
    return None


def _title(b: OCRBox) -> bool:
    # On the raw text: normalizing drops the colon that tells "POWER UP: RAICHU" from the button.
    return re.match(r"\s*power\s*up\s*:", b.text, re.I) is not None


def _dialog(boxes) -> bool:
    return any(_title(b) for b in boxes) or any("→" in b.text or "->" in b.text for b in boxes)


def _dialog_buttons(image, boxes) -> tuple[OCRBox | None, OCRBox | None, str]:
    """(confirm, cancel, the words below the dialog title)."""
    top = min((b.center_y for b in boxes if _title(b)), default=image.height * .5)
    lower = [b for b in boxes if b.center_y > top]
    confirm = next((b for b in lower if gbl_vision.normalize(b.text) == "power up"), None)
    cancel = next((b for b in lower if gbl_vision.normalize(b.text) == "cancel"), None)
    return confirm, cancel, " ".join(gbl_vision.normalize(b.text) for b in lower)


def speech(image: Image.Image, boxes: Sequence[OCRBox]) -> bool:
    """A character's speech box: sentences along the bottom and nothing else readable.

    The professor's "Good job with your Field Research" comes up when a claim earns
    the day's research stamp (the SE, 5 Dec); nothing on it but the text, tapped through.
    """
    low = [b for b in boxes if b.center_y > .78 * image.height]
    words = sum(len(b.text.split()) for b in low)
    middle = [b for b in boxes if .1 * image.height < b.center_y < .78 * image.height]
    return words >= 6 and not middle


async def close_dialog(phone) -> None:
    """Tap through any speech, then CANCEL an open power-up dialog (it slides in, so look twice)."""
    for _ in range(15):
        image, boxes = await phone.read()
        if not speech(image, boxes):
            break
        await phone.tap([image.width // 2, int(image.height * .85)], image)
        await asyncio.sleep(1.5)
    for _ in range(3):
        image, boxes = await phone.read()
        if not _dialog(boxes):
            return
        _confirm, cancel, _words = _dialog_buttons(image, boxes)
        if cancel is not None:
            await phone.tap_box(cancel, image)
        await asyncio.sleep(1.5)


async def find_and_open(phone, c: Candidate) -> None:
    image, boxes = await starter.open_storage(phone)
    term = f"{c.dex}&cp{c.cp}"
    if phone.ios:
        await clear_pokemon._enter_query_ios(phone, term, image, boxes)
    else:
        await clear_pokemon._enter_query_android(phone, term, image, boxes)
    names = {c.species: c.dex}

    def found(i, b):
        return any(t.cp == c.cp for t in meltan_box.read_tiles(i, b, names))
    ok, image, boxes = await phone.settle(found, timeout=10)
    if not ok:
        raise StepFailed(f"{phone.name}: no CP {c.cp} {c.name} in storage now (saved {phone.save(image, 'not-found')})")
    tile = next(t for t in meltan_box.read_tiles(image, boxes, names) if t.cp == c.cp)
    await phone.tap([tile.box.center_x, tile.box.center_y + int(image.height * clear_pokemon.TILE_RISE)], image)
    ok, image, boxes = await phone.settle(lambda i, b: page_cp(i, b) == c.cp, timeout=8)
    if not ok:
        raise StepFailed(f"{phone.name}: the CP {c.cp} {c.name} page did not open (saved {phone.save(image, 'no-page')})")


async def power_once(phone, c: Candidate) -> bool:
    """One level up on the open page. True once the CP has risen."""
    image, boxes = await phone.read()
    before = page_cp(image, boxes) or c.cp
    xl_before = xl_count(image, boxes)
    dust_before = stardust(image, boxes)
    button = _detail_button(image, boxes)
    if button is None:
        await phone.swipe([image.width // 2, int(image.height * .72)],
                          [image.width // 2, int(image.height * .45)], image)
        await asyncio.sleep(1.2)
        image, boxes = await phone.read()
        xl_before = xl_before if xl_before is not None else xl_count(image, boxes)
        dust_before = dust_before if dust_before is not None else stardust(image, boxes)
        button = _detail_button(image, boxes)
    if button is None:
        raise StepFailed(f"{phone.name}: no POWER UP on {c.name}'s page (saved {phone.save(image, 'no-power-up')})")
    await phone.tap_box(button, image)
    # The dialog slides up: read it only once both of its buttons are on screen.
    ok, image, boxes = await phone.settle(
        lambda i, b: _dialog(b) and None not in _dialog_buttons(i, b)[:2], timeout=8)
    if not _dialog(boxes):
        raise StepFailed(f"{phone.name}: the power-up dialog did not open (saved {phone.save(image, 'no-dialog')})")
    confirm, cancel, words = _dialog_buttons(image, boxes)
    if re.search(r"\bxl\b", words) or "rare candy" in words or confirm is None:
        phone.save(image, "dialog")
        await close_dialog(phone)
        why = "it asks for Candy XL or Rare Candy" if confirm else "it has no POWER UP button"
        raise StepFailed(f"{phone.name}: {c.name}'s power-up dialog refused: {why}")
    target = preview_target(boxes)
    await phone.tap_box(confirm, image)
    await asyncio.sleep(1.5)
    image, boxes = await phone.read()
    yes = find_box(boxes, "yes", exact=True)
    if yes is not None:
        await phone.tap_box(yes, image)
    def risen(i, b):
        # The Pokémon's head or wings can sit over its CP (Rayquaza, Palkia, 5 Dec), so the
        # stardust, which nothing covers, also proves it: it falls by one power-up's price.
        if _dialog(b):
            return False
        cp = page_cp(i, b)
        if cp is not None and (cp == target or (target is None and cp > before)):
            return True
        dust = stardust(i, b)
        return dust_before is not None and dust is not None and 0 < dust_before - dust <= MAX_DUST_STEP
    ok, image, boxes = await phone.settle(risen, timeout=10)
    if not ok:
        raise StepFailed(f"{phone.name}: {c.name}'s power-up was not confirmed (saved {phone.save(image, 'no-rise')})")
    previous = c.cp
    c.cp = target or page_cp(image, boxes) or c.cp
    remember_cp(c.device, c.dex, previous, c.cp)
    c.used += 1
    xl_after = xl_count(image, boxes)
    if xl_before is not None and xl_after is not None and xl_after < xl_before:
        raise StepFailed(f"{phone.name}: {c.name} spent Candy XL ({xl_before} → {xl_after}); stopping")
    return True


async def power_up(phone, step: Step) -> tuple[int, str | None]:
    """Power-ups made, and why it stopped early (None when all went in)."""
    c = step.who
    done = 0
    try:
        await find_and_open(phone, c)
        for _ in range(step.times):
            await power_once(phone, c)
            done += 1
        return done, None
    except StepFailed as exc:
        return done, str(exc)
    finally:
        log(f"{phone.name}: {c.name} powered up {done}/{step.times} (now CP {c.cp})")
        with contextlib.suppress(Exception):
            await close_dialog(phone)
            await phone.go_home()


# --- one phone, then the fleet ---------------------------------------------------------

def load_plan(device: str, machine: str, gd) -> raid_plan.AccountPlan:
    rows, _where = raid_scan.read_scan(device, None, machine)
    scans = [raid_inventory.SpeciesScan.from_dict(r) for r in rows]
    if not scans:
        raise StepFailed(f"no raid scan for {device}; run `raidspend.py --scan --devices {device}`")
    return raid_plan.build(device, scans, gd)


@dataclass
class Outcome:
    name: str
    lines: list[str] = field(default_factory=list)
    ok: bool = True
    claim: bool = False
    new_pills: Counter = field(default_factory=Counter)


async def run_phone(name: str, owners, machines, fleet, gd, args) -> Outcome:
    out = Outcome(name)
    try:
        account = await asyncio.to_thread(load_plan, name, owners.get(name, "local"), gd)
        pool = candidates(account, gd)
        async with remote_target.open_fleet_phone(name, SHOTS, machine=owners[name],
                                                  machines=machines, fleet=fleet) as phone:
            await close_dialog(phone)  # one left open by an interrupted run hides the map
            await phone.go_home()
            powered = 0
            before: Counter | None = None
            for round_ in range(3):
                tasks, now = await read_tasks(phone)
                if before is None:
                    # --claim-only: rewards from an earlier run, so every pill but orange, which
                    # can as well be a field task that has nothing to do with power-ups.
                    before = Counter(orange=now["orange"]) if args.claim_only else now
                open_tasks = [t for t in tasks if t.left]
                if round_ == 0:
                    out.lines.append("tasks: " + (", ".join(t.describe() for t in tasks) or "no power-up tasks")
                                     + (f"; claim pills {dict(now)}" if now else ""))
                if not open_tasks or args.claim_only:
                    # A finished card turns into a pill: the pills that appeared are the power-up rewards.
                    out.new_pills = now - before
                    out.claim = bool(out.new_pills)
                    if powered and not out.claim:
                        # Power-ups that finished a task always leave a pill: not seeing one means
                        # it was misread, so the phone is left on for a rerun, not locked.
                        out.ok = False
                        out.lines.append(f"powered up {powered} time(s) but no new reward pill appeared")
                    break
                steps = plan_steps(open_tasks, pool, gd)
                out.lines.append("plan: " + "; ".join(f"{s.who.describe()} ×{s.times}" for s in steps))
                if args.plan:
                    break
                for step in steps:
                    done, why = await power_up(phone, step)
                    powered += done
                    out.lines.append(f"powered {step.who.name} ×{done}/{step.times} (now CP {step.who.cp})"
                                     + (f"; stopped: {why}" if why else ""))
                    if why and not done:
                        step.who.used = 10 ** 6  # gave nothing: out of the pool for the next round
            else:
                out.ok = False
                out.lines.append("tasks still open after three rounds")
    except Exception as exc:
        out.ok = False
        out.lines.append(f"FAILED: {type(exc).__name__}: {exc}")
    return out


def catch(name: str) -> int:
    """Catch the encounter a reward opened, with the fleet's catcher, screen left on."""
    root = Path(__file__).resolve().parent.parent
    # --no-sleep: the catcher locks an iPhone when it ends, and nothing can unlock one
    # remotely (the SE, 5 Dec).
    # --mode encounter --count 1: catch this one only. In auto mode the catcher goes on to
    # press any claim pill it sees afterwards, the orange one included (oneplus, 5 Dec).
    try:
        return subprocess.call([sys.executable, str(root / "catch.py"), "--devices", name, "--mode", "encounter",
                                "--count", "1", "--no-sleep"], cwd=root, timeout=300)
    except subprocess.TimeoutExpired:
        log(f"{name}: the catch took over 5 minutes; stopped")
        return 1


@contextlib.asynccontextmanager
async def _phone(name, owners, machines, fleet):
    """Open the phone, waiting out a catcher that has only just let it go."""
    for attempt in range(4):
        try:
            async with remote_target.open_fleet_phone(name, SHOTS, machine=owners[name],
                                                      machines=machines, fleet=fleet) as phone:
                yield phone
                return
        except pokemon_fleet.FleetError as exc:
            if "already controlled" not in str(exc) or attempt == 3:
                raise
            await asyncio.sleep(10)


async def claim_one(name, colour, owners, machines, fleet) -> str:
    """Press one pill of this colour (None: any colour): "item", "encounter" (caught after), "none" when none is left,
    or "breakthrough-item"/"breakthrough-encounter" when the Breakthrough had to be claimed first."""
    async with _phone(name, owners, machines, fleet) as phone:
        image, boxes = await phone.read()
        if encounter_screen(image, boxes):
            return "pending"  # a reward's encounter already up: catch it before anything else
        await close_dialog(phone)
        await phone.go_home()
        try:
            image, boxes = await open_research(phone)
        except StepFailed:
            # The way in can open an encounter instead of the list (moto-g's
            # Growlithe, 22 Dec 2026): that is a catch to make, not a failure.
            image, boxes = await phone.read()
            if encounter_screen(image, boxes):
                return "pending"
            raise
        prefix = ""
        for _ in range(TODAY_PAGES):
            target = breakthrough(boxes)
            if target is not None:
                prefix = "breakthrough-"
                break
            target = next((b for b, c in claimable(image, boxes) if colour is None or c == colour), None)
            if target is not None:
                break
            if any("daily activities" in gbl_vision.normalize(b.text) for b in boxes):
                return "none"
            await phone.swipe([image.width // 2, int(image.height * .75)],
                              [image.width // 2, int(image.height * .4)], image, scroll=True)
            image, boxes = await phone.read()
        else:
            return "none"
        shown = len(claimable(image, boxes)) + (prefix != "")
        await phone.tap_box(target, image)
        # An item reward plays over the list and leaves it; an encounter takes the screen;
        # a stamp brings the professor's "Good job with your Field Research" speech first
        # (the SE, 5 Dec), which is tapped through.
        for _ in range(12):
            await asyncio.sleep(2.0)
            image, boxes = await phone.read()
            if on_research(image, boxes):
                left = len(claimable(image, boxes)) + (breakthrough(boxes) is not None)
                if colour is None and left >= shown:
                    return "unchanged"
                return prefix + "item"
            if encounter_screen(image, boxes):
                phone.save(image, "reward-encounter")
                return prefix + "encounter"
            await phone.tap([image.width // 2, int(image.height * .85)], image)
        raise StepFailed(f"{name}: the reward never settled (saved {phone.save(image, 'reward')})")


async def claim_everything(o: Outcome, owners, machines, fleet) -> None:
    """Claim every finished card on the TODAY tab, whatever its colour, and catch what opens.

    The starter's research step (user, 22 Dec 2026: the gym step scrolled past the
    rewards and nothing ever claimed them). One pass presses one pill, so a refused
    claim (a full Item Bag) is seen as a list that stops getting shorter.
    """
    claimed = caught = unchanged = 0
    for _ in range(CLAIM_PASSES):
        try:
            got = await claim_one(o.name, None, owners, machines, fleet)
        except Exception as exc:
            o.ok = False
            o.lines.append(f"stopped claiming: {type(exc).__name__}: {exc}")
            break
        if got == "none":
            break
        if got == "unchanged":
            # Another card can slide into view as one is claimed; only a run of these is a refusal.
            unchanged += 1
            if unchanged >= 3:
                o.ok = False
                o.lines.append("the reward list stopped getting shorter; the game may be refusing the claim")
                break
            continue
        unchanged = 0
        claimed += got != "pending"
        if got == "pending" or got.endswith("encounter"):
            log(f"{o.name}: a reward opened an encounter; catching it")
            if await asyncio.to_thread(catch, o.name):
                o.ok = False
                o.lines.append("a reward's catch did not finish cleanly")
                break
            caught += 1
        else:
            log(f"{o.name}: claimed a reward")
    else:
        o.lines.append(f"stopped after {CLAIM_PASSES} passes")
    o.lines.append(f"claimed {claimed} finished research reward(s), {caught} caught" if claimed or caught
                   else "no finished research to claim")
    try:
        async with _phone(o.name, owners, machines, fleet) as phone:
            await phone.go_home()
    except Exception as exc:
        o.lines.append(f"could not return to the map: {exc}")


async def claim_all(o: Outcome, owners, machines, fleet) -> None:
    """Claim the pills the power-ups produced, one at a time."""
    for colour, count in o.new_pills.items():
        claimed = tries = 0
        while claimed < count and tries < count + 3:
            tries += 1
            try:
                got = await claim_one(o.name, colour, owners, machines, fleet)
            except Exception as exc:
                o.ok = False
                log(f"{o.name}: could not claim a {colour} pill: {exc}")
                return
            if got == "none":
                log(f"{o.name}: no {colour} pill left to claim")
                break
            if got == "pending":
                log(f"{o.name}: a reward encounter is already open; catching it first")
                await asyncio.to_thread(catch, o.name)
                continue
            if got.startswith("breakthrough-"):
                log(f"{o.name}: claimed the Research Breakthrough first (the game holds other rewards until it is)")
                if got.endswith("encounter") and await asyncio.to_thread(catch, o.name):
                    o.ok = False
                    log(f"{o.name}: the Breakthrough catch did not finish cleanly")
                continue
            claimed += 1
            if got == "encounter":
                log(f"{o.name}: a {colour} reward opened an encounter; catching it")
                if await asyncio.to_thread(catch, o.name):
                    o.ok = False
                    log(f"{o.name}: the catch did not finish cleanly")
            else:
                log(f"{o.name}: claimed a {colour} reward")


async def discover_accounts(fleet, local_only: bool):
    return await special_trade.discover_fleet(fleet, local_only=local_only)


async def phones_by_handset(fleet, local_only: bool):
    """Every attached phone under its own name, with no trading-account aliases."""
    machines = fleet_entrypoint.machine_configs()
    if local_only:
        here = await special_trade.attached(fleet)
        return here, dict.fromkeys(here, fleet_entrypoint.local_machine(machines)), machines
    owners, _ = await asyncio.to_thread(remote_target.discover_attached_devices, fleet, machines)
    return {n: fleet.devices[n] for n in owners if n in fleet.devices}, owners, machines


async def run(args) -> int:
    if args.claim_all and args.plan:
        targets = ", ".join(args.devices) if args.devices else "every attached phone"
        scope = "on this computer" if args.local else "across configured computers"
        screens = "Leave screens on." if args.no_sleep else "Turn screens off except on iPhones with errors."
        log(
            f"Plan for {targets} {scope}. Would claim all finished TODAY cards, including field research "
            f"and the Research Breakthrough, and catch any encounters they open. {screens} No phones contacted."
        )
        return 0
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    # Rewards sit on each phone's own TODAY page, so claiming goes by handset. The
    # trading aliases file the razr under the oneplus, which skipped its claims.
    find = phones_by_handset if args.claim_all else discover_accounts
    here, owners, machines = await find(fleet, args.local)
    wanted = args.devices or sorted(here)
    for _ in range(3):
        # A phone just woken can be missing from the device list for a moment (the SE, 5 Dec).
        if not [n for n in wanted if n not in here]:
            break
        await asyncio.sleep(20)
        here, owners, machines = await find(fleet, args.local)
    missing = [n for n in wanted if n not in here]
    if missing:
        log(f"not attached: {', '.join(missing)}")
    wanted = [n for n in wanted if n in here]
    if args.claim_all:
        # No raid scan is needed: nothing is powered up.
        outcomes = [Outcome(n) for n in wanted]
        await asyncio.gather(*(claim_everything(o, owners, machines, fleet) for o in outcomes))
        for o in outcomes:
            for line in o.lines:
                log(f"{o.name}: {line}")
        if not args.no_sleep:
            await asyncio.gather(*(sleep_screen(o, owners, machines, fleet) for o in outcomes))
        return 0 if outcomes and all(o.ok for o in outcomes) else 1
    gd = await asyncio.to_thread(raid_gamedata.load)
    outcomes = await asyncio.gather(*(run_phone(n, owners, machines, fleet, gd, args) for n in wanted))
    for o in outcomes:
        for line in o.lines:
            log(f"{o.name}: {line}")
    if not args.plan:
        for o in outcomes:
            if o.claim:
                await claim_all(o, owners, machines, fleet)
        if not args.no_sleep:
            await asyncio.gather(*(sleep_screen(o, owners, machines, fleet) for o in outcomes))
    return 0 if all(o.ok for o in outcomes) else 1


async def sleep_screen(o: Outcome, owners, machines, fleet) -> None:
    """Screens off at the end; an iPhone only after a clean run, since only a hand can unlock it."""
    spec = fleet.devices[o.name]
    if spec.platform == "ios" and not o.ok:
        log(f"{o.name}: leaving the iPhone's screen on so it can be rerun")
        return
    try:
        async with remote_target.open_fleet_phone(o.name, SHOTS, machine=owners[o.name],
                                                  machines=machines, fleet=fleet) as phone:
            await meltan_box.lock_screen(phone, spec)
    except Exception as exc:
        log(f"{o.name}: could not switch the screen off: {exc}")


def parse_args(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--devices", nargs="+", help="only these phones (default: every attached phone)")
    parser.add_argument("--local", action="store_true", help="only phones attached to this computer")
    parser.add_argument("--plan", action="store_true",
                        help="preview power-ups after reading tasks, or describe --claim-all without contacting phones")
    parser.add_argument("--no-sleep", action="store_true", help="leave screens on at the end")
    parser.add_argument("--claim-only", action="store_true",
                        help="power nothing up; claim every finished-task pill except orange (field research) ones")
    parser.add_argument("--claim-all", action="store_true",
                        help="power nothing up; claim every finished card on the TODAY tab, field research "
                             "and the Research Breakthrough included, and catch the encounters they open")
    return parser.parse_args(arguments)


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))
