#!/usr/bin/env python3
"""Keep the best XXL and the best XXS of a species and clear the ordinary extras.

The samsung held 1,166 XXL/XXS (22 Dec 2026); the owner keeps only the largest
and the smallest of each.  The game has no search for that, so one small group
of species at a time is opened, every page's height and weight is read, and
each species' best is tagged `BestSize`.  Extras may go only when

* every copy in the group was read, each a different page;
* no copy with a keeper's CP (or HP) is left untagged, so every keeper has the tag; and
* the transfer matches no more than the copies read minus the ones kept.

Tags live in the game, so a run that stops part-way loses nothing.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

from . import clear_pokemon, ender_tag98, ender_transfer, gbl_vision

TAG = "BestSize"
SIZES = {"xxl": max, "xxs": min}
UNKNOWN = 0               # a nickname: the copy is kept, whatever it is
GROUP_COPIES = 60         # pages read for one group


@dataclass(frozen=True)
class Page:
    dex: int
    cp: int
    hp: int
    height: float
    weight: float


def _measure(boxes, unit: str) -> float | None:
    for box in boxes:
        match = re.fullmatch(rf"([\d.,]+)\s*{unit}", box.text.strip(), re.I)
        if match:
            try:
                return float(match[1].replace(",", ""))
            except ValueError:
                return None
    return None


def read_page(image, boxes, names: dict[int, str], *, nameless: bool = False) -> Page | None:
    """One detail page, or None unless species, CP, HP, height and weight were all read.

    `nameless` accepts a page whose name is no species, as `UNKNOWN`, and one whose
    CP is hidden behind the model (a Tentacruel's crown), as CP 0.
    """
    from .research_powerup import page_cp
    token = clear_pokemon.normalize_species_token
    seen = {token(b.text) for b in boxes if .36 * image.height < b.center_y < .5 * image.height}
    dexes = [dex for dex, name in names.items() if token(name) in seen]
    hp = next((m for b in boxes if (m := re.fullmatch(r"\d+\s*/\s*(\d+)\s*HP", b.text.strip(), re.I))), None)
    cp, height, weight = page_cp(image, boxes), _measure(boxes, "m"), _measure(boxes, "kg")
    if nameless:
        dexes, cp = dexes or [UNKNOWN], cp or 0
    if len(dexes) != 1 or hp is None or cp is None or height is None or weight is None:
        return None
    return Page(dexes[0], int(cp), int(hp[1]), height, weight)


def keepers(pages, size: str) -> dict[int, Page]:
    """The largest (xxl) or smallest (xxs) of each species; weight settles equal heights."""
    best: dict[int, Page] = {}
    for page in pages:
        if page.dex == UNKNOWN:
            best[-len(best) - 1] = page  # every one of them stays
            continue
        held = best.get(page.dex)
        best[page.dex] = page if held is None else SIZES[size](held, page, key=lambda p: (p.height, p.weight))
    return best


async def read_group(phone, term: str, names: dict[int, str]) -> list[Page]:
    """Every match of `term`, opened once and swiped through; raises unless all were read."""
    count, image, boxes, _ = await clear_pokemon._apply_and_verify_query(phone, term, require_exact=True)
    tiles = clear_pokemon.safe_grid_tiles(image, boxes)
    if not count or not tiles:
        return []
    await phone.tap_box(tiles[0], image)
    pages: list[Page] = []

    async def swipe(image):
        y = int(image.height * .25)
        await phone.swipe([int(image.width * .85), y], [int(image.width * .15), y], image)
        await asyncio.sleep(.8)

    for _ in range(count):
        for _attempt in range(3):
            ok, image, boxes = await phone.settle(
                lambda i, b: (page := read_page(i, b, names)) is not None and page not in pages, timeout=6)
            # The game drops a swipe now and then; only a page that never moved is swiped again.
            if ok or not pages or read_page(image, boxes, names) != pages[-1]:
                break
            await swipe(image)
        page = read_page(image, boxes, names)
        if not ok:
            page = read_page(image, boxes, names, nameless=True)
            # Whatever is missing, the rest must differ from every page already read.
            ok = page is not None and all((page.hp, page.height, page.weight) != (p.hp, p.height, p.weight)
                                          for p in pages)
        if not ok:
            raise clear_pokemon.ClearSafetyError(
                f"{phone.name}: read {len(pages)} of {count} size pages ({phone.save(image, 'size-page')})")
        pages.append(page)
        if len(pages) < count:
            await swipe(image)
    return pages


async def clear_group(phone, size: str, dexes, names, junk_term, *, plan: bool) -> int:
    """Read, tag the best, prove the tags, then clear the rest.  Answers how many went."""
    group = f"{clear_pokemon.format_dex_ranges(sorted(dexes))}&{size}"
    pages = await read_group(phone, group, names)
    await phone.go_home()
    best = keepers(pages, size)
    extras = len(pages) - len(best)
    for page in best.values():
        phone.say(f"best {size.upper()} {names.get(page.dex, 'nickname, kept')}: {page.height}m, {page.weight}kg, CP {page.cp}")
    if plan or extras <= 0:
        return max(0, extras)
    by_cp = {f"cp{p.cp}" if p.cp else f"hp{p.hp}" for p in best.values()}
    # Each keeper matches its search until it is tagged, so none left means all are.  A
    # misread CP matches nobody and leaves the total short: HP then finds that keeper.
    for marks in (by_cp, {f"hp{p.hp}" for p in best.values()}):
        search = f"{group}&!#{TAG}&{','.join(sorted(marks))}"
        await ender_tag98.tag_phone(phone, search, tag_name=TAG)
        bare = (await clear_pokemon._apply_and_verify_query(phone, search, require_exact=True))[0]
        tagged = (await clear_pokemon._apply_and_verify_query(phone, f"{group}&#{TAG}", require_exact=True))[0]
        if tagged >= len(best):
            break
        await phone.go_home()
    if bare or tagged < len(best):
        raise clear_pokemon.ClearSafetyError(
            f"{phone.name}: {bare} keeper(s) untagged, {tagged} tagged of {len(best)}; nothing sent")
    await phone.go_home()
    return await ender_transfer.transfer(phone, junk_term(size, dexes), limit=len(pages) - tagged, include={size})


async def clear_sizes(phone, species, names, junk_term, room: int, *, plan: bool, deadline: float, count) -> int:
    """Work through `species` until `room` went or the time is up; answers how many went."""
    from . import storage_autoclean
    sent = 0
    tag_ready = plan
    for size in SIZES:
        pending = [species[i:i + 40] for i in range(0, len(species), 40)]
        while pending:
            if sent >= room or time.monotonic() >= deadline:
                return sent
            dexes = pending.pop(0)
            extras = await count(phone, junk_term(size, dexes))
            if extras < 2:
                continue
            if len(dexes) > 1 and (await count(phone, f"{clear_pokemon.format_dex_ranges(dexes)}&{size}") > GROUP_COPIES):
                half = len(dexes) // 2
                pending[:0] = [dexes[:half], dexes[half:]]
                continue
            phone.__dict__.pop("_rescue_grid", None)
            if not tag_ready:
                await phone.go_home()
                await storage_autoclean.ensure_tag(phone, TAG)
                tag_ready = True
            await phone.go_home()
            try:
                gone = await clear_group(phone, size, dexes, names, junk_term, plan=plan)
            except clear_pokemon.ClearSafetyError as exc:
                if "outcome unverified" in str(exc):
                    raise
                phone.say(f"left this group alone: {exc}")
                await ender_transfer.dismiss_selection(phone)
                await phone.go_home()
                continue
            sent += gone
            phone.say(f"extra {size.upper()}: {'would send' if plan else 'sent'} {gone} "
                      f"(#{clear_pokemon.format_dex_ranges(dexes)})")
    return sent
